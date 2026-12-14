"""Deterministic layered SVG rendering and source-preserving SVG edits."""
from __future__ import annotations

import copy
import hashlib
import html
import json
import math
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from .caseio import sha256_file
from .fonts import FontMetrics

EDGE_ORDER = ("activate", "inhibit", "bind", "modify", "transport", "contain", "sequence")
EDGE_LABELS = {
    "activate": ("activation", "激活"), "inhibit": ("inhibition", "抑制"),
    "bind": ("binding", "结合"), "modify": ("modification", "修饰"),
    "transport": ("transport", "转运"), "contain": ("containment", "包含"),
    "sequence": ("sequence", "时序"),
}


def esc(value):
    return html.escape(str(value if value is not None else ""), quote=True)


def num(value):
    return f"{float(value):.2f}".rstrip("0").rstrip(".")


def _rect(x, y, w, h, **attrs):
    extra = " ".join(f'{k.replace("_", "-")}="{esc(v)}"' for k, v in attrs.items())
    return f'<rect x="{num(x)}" y="{num(y)}" width="{num(w)}" height="{num(h)}" {extra}/>'


def _line(x1, y1, x2, y2, **attrs):
    extra = " ".join(f'{k.replace("_", "-")}="{esc(v)}"' for k, v in attrs.items())
    return f'<line x1="{num(x1)}" y1="{num(y1)}" x2="{num(x2)}" y2="{num(y2)}" {extra}/>'


def _path(d, **attrs):
    extra = " ".join(f'{("class" if k == "class_" else k.replace("_", "-"))}="{esc(v)}"' for k, v in attrs.items())
    return f'<path d="{esc(d)}" {extra}/>'


def _text(x, y, value, **attrs):
    extra = " ".join(f'{("class" if k == "class_" else k.replace("_", "-"))}="{esc(v)}"' for k, v in attrs.items())
    return f'<text x="{num(x)}" y="{num(y)}" {extra}>{esc(value)}</text>'


class SVGBuilder:
    def __init__(self, width, height, title, font_family):
        self.width, self.height = int(round(width)), int(round(height))
        self.font_family = font_family
        self.layers = {name: [] for name in ("background", "zones", "edges", "nodes", "labels", "legend", "annotations")}
        self.counter = 0
        self.title = title or "Source-bound scientific schematic"

    def uid(self, prefix="element"):
        self.counter += 1
        return f"{prefix}-{self.counter}"

    def add(self, layer, markup):
        self.layers[layer].append(markup)

    def defs(self):
        markers = []
        specs = {
            "arrow-activate": ("#23856D", "M0,0 L10,5 L0,10 z"),
            "arrow-bind": ("#3973AC", "M0,0 L10,5 L0,10 z"),
            "arrow-bind-start": ("#3973AC", "M0,0 L10,5 L0,10 z"),
            "arrow-activate-start": ("#23856D", "M0,0 L10,5 L0,10 z"),
            "arrow-transport-start": ("#148A9C", "M0,0 L10,5 L0,10 z"),
            "arrow-sequence-start": ("#5254A3", "M0,0 L10,5 L0,10 z"),
            "arrow-transport": ("#148A9C", "M0,0 L10,5 L0,10 z"),
            "arrow-sequence": ("#5254A3", "M0,0 L10,5 L0,10 z"),
        }
        for marker_id, (color, d) in specs.items():
            orient = "auto-start-reverse" if marker_id.endswith("-start") else "auto"
            markers.append(f'<marker id="{marker_id}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="{orient}" markerUnits="strokeWidth"><path d="{d}" fill="{color}"/></marker>')
        for marker_id, color, d in (
            ("arrow-modify", "#C47F17", "M5,0 L10,5 L5,10 L0,5 z"),
            ("arrow-contain", "#6C7585", "M5,0 L10,5 L5,10 L0,5 z"),
        ):
            markers.append(f'<marker id="{marker_id}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto" markerUnits="strokeWidth"><path d="{d}" fill="white" stroke="{color}" stroke-width="1.5"/></marker>')
        return "<defs>" + "".join(markers) + "</defs>"

    def render(self):
        description = "Editable source-bound scientific figure. Scientific entities and relationships are stored as SVG groups with stable IDs and text elements."
        parts = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.width}" height="{self.height}" viewBox="0 0 {self.width} {self.height}" role="img" aria-labelledby="figure-title figure-desc">',
            f'<title id="figure-title">{esc(self.title)}</title><desc id="figure-desc">{esc(description)}</desc>',
            self.defs(),
            f'<style>text{{font-family:{esc(self.font_family)},sans-serif;fill:#172033}} .edge{{fill:none;stroke-linecap:round;stroke-linejoin:round}} .node-label{{text-anchor:middle;dominant-baseline:middle}}</style>',
        ]
        for name, content in self.layers.items():
            parts.append(f'<g id="layer-{name}">' + "".join(content) + "</g>")
        parts.append("</svg>")
        return "\n".join(parts)


def _node_dimensions(nodes, metrics, style):
    dimensions = {}
    for node in nodes:
        nid = str(node.get("id", ""))
        font_size = int(node.get("font_size") or style["font"]["node_size"])
        explicit_width = float(node.get("width") or 0)
        max_text_width = max(70, (explicit_width - 28) if explicit_width else 210)
        lines = metrics.wrap(node.get("label", node.get("name", "")), font_size, max_text_width)
        text_width = max([metrics.width(line, font_size) for line in lines] or [100])
        width = explicit_width or min(250, max(112, text_width + 30))
        height = float(node.get("height") or max(56, len(lines) * (font_size + 5) + 22))
        dimensions[nid] = {"w": width, "h": height, "lines": lines, "font_size": font_size}
    return dimensions


def _ranks(nodes, edges):
    explicit = {str(n["id"]): n.get("rank") for n in nodes if isinstance(n.get("rank"), (int, float))}
    directed = [e for e in edges if e.get("kind") not in ("bind", "contain") and e.get("direction") != "bidirectional"]
    adjacency = {str(n["id"]): [] for n in nodes}
    indegree = {str(n["id"]): 0 for n in nodes}
    for edge in directed:
        src, dst = str(edge.get("src", edge.get("source"))), str(edge.get("dst", edge.get("target")))
        if src in adjacency and dst in adjacency and src != dst:
            if edge.get("direction") == "reverse":
                src, dst = dst, src
            adjacency[src].append(dst)
            indegree[dst] += 1
    queue = [nid for nid, degree in indegree.items() if degree == 0]
    order = []
    while queue:
        src = queue.pop(0)
        order.append(src)
        for dst in adjacency[src]:
            indegree[dst] -= 1
            if indegree[dst] == 0:
                queue.append(dst)
    ranks = {str(n["id"]): int(explicit.get(str(n["id"]), 0) or 0) for n in nodes}
    for src in order:
        for dst in adjacency[src]:
            if dst not in explicit:
                ranks[dst] = max(ranks[dst], ranks[src] + 1)
    for node in nodes:
        nid = str(node["id"])
        if nid not in order and nid not in explicit and adjacency[nid]:
            ranks[nid] = max(ranks.values(), default=0)
    return ranks


def _zones_for(graph, nodes):
    zones = list(graph.get("zones") or [])
    known = {str(z.get("id")) for z in zones}
    for node in nodes:
        zone = node.get("zone") or node.get("compartment")
        if zone and str(zone) not in known:
            zones.append({"id": str(zone), "label": str(zone)})
            known.add(str(zone))
    positions = {id(zone): index for index, zone in enumerate(zones)}
    return sorted(zones, key=lambda zone: zone.get("order", positions[id(zone)]))


def _zone_demand(zone, nodes, ranks, dimensions, orientation="LR"):
    zone_nodes = [n for n in nodes if str(n.get("zone") or n.get("compartment")) == str(zone.get("id"))]
    groups = {}
    for node in zone_nodes:
        groups.setdefault(ranks[str(node["id"])], []).append(node)
    if orientation == "TB":
        required = sum(max(dimensions[str(n["id"])]["h"] for n in group) for group in groups.values()) + 14 * max(0, len(groups) - 1)
    else:
        required = max((sum(dimensions[str(n["id"])]["h"] for n in group) + 14 * (len(group) - 1) for group in groups.values()), default=0)
    return max(120, required + 72)


def _barycentric(groups, edges):
    for _ in range(2):
        positions = {str(n["id"]): i for group in groups.values() for i, n in enumerate(group)}
        for rank in sorted(groups):
            def score(node):
                nid = str(node["id"])
                neighbors = []
                for edge in edges:
                    src, dst = str(edge.get("src", edge.get("source"))), str(edge.get("dst", edge.get("target")))
                    if src == nid and dst in positions:
                        neighbors.append(positions[dst])
                    elif dst == nid and src in positions:
                        neighbors.append(positions[src])
                return sum(neighbors) / len(neighbors) if neighbors else positions[nid]
            groups[rank] = sorted(groups[rank], key=lambda n: (score(n), str(n["id"])))
    return groups


def _overlap(a, b, gap=2):
    return not (a["x"] + a["w"] / 2 + gap <= b["x"] - b["w"] / 2 or
                b["x"] + b["w"] / 2 + gap <= a["x"] - a["w"] / 2 or
                a["y"] + a["h"] / 2 + gap <= b["y"] - b["h"] / 2 or
                b["y"] + b["h"] / 2 + gap <= a["y"] - a["h"] / 2)


def _layout(graph, nodes, edges, dimensions, width, height, style):
    canvas = graph.get("canvas") or {}
    margin = float(canvas.get("margin") or style["canvas"]["margin"])
    title_h = style["canvas"]["title_height"] if graph.get("title") else 30
    legend_h = style["canvas"]["legend_height"]
    top, bottom = margin + title_h, height - legend_h - margin
    left, right = margin, width - margin
    orientation = (graph.get("layout") or {}).get("orientation", graph.get("orientation", "LR")).upper()
    ranks = _ranks(nodes, edges)
    if not edges and len(nodes) > 2:
        columns = min(4, math.ceil(math.sqrt(len(nodes) * 1.4)))
        ranks = {str(n["id"]): i % columns for i, n in enumerate(nodes)}
    groups = {}
    for node in nodes:
        groups.setdefault(ranks[str(node["id"])], []).append(node)
    groups = _barycentric(groups, edges)
    boxes = {}
    zones = _zones_for(graph, nodes)
    zone_rects = []
    if zones:
        demands = [_zone_demand(zone, nodes, ranks, dimensions, orientation) for zone in zones]
        total_demand = sum(demands) or 1
        max_node_width = max((dimensions[str(node["id"])]["w"] for node in nodes), default=112)
        node_pad = max_node_width / 2 + 16
        zone_left, zone_right = left + node_pad, right - node_pad
        rank_values = sorted(set(ranks.values())) or [0]
        min_rank, max_rank = min(rank_values), max(rank_values)
        rank_mid = (min_rank + max_rank) / 2
        rank_spacing = min(max_node_width + 38, (zone_right - zone_left) / (max_rank - min_rank)) if max_rank > min_rank else 0
        y = top
        for zone, demand in zip(zones, demands):
            zone_h = (bottom - top) * demand / total_demand
            zone_rects.append({"id": str(zone.get("id")), "label": zone.get("label", zone.get("id")), "x": left, "y": y, "w": right - left, "h": zone_h})
            zone_nodes = [n for n in nodes if str(n.get("zone") or n.get("compartment")) == str(zone.get("id"))]
            zone_groups = {}
            for node in zone_nodes:
                zone_groups.setdefault(ranks[str(node["id"])], []).append(node)
            if orientation == "TB":
                content_h = sum(max(dimensions[str(n["id"])]["h"] for n in group) for group in zone_groups.values()) + 14 * max(0, len(zone_groups) - 1)
                cursor_y = y + max(38, (zone_h - content_h) / 2)
                for rank in sorted(zone_groups):
                    group = zone_groups[rank]
                    rank_h = max(dimensions[str(n["id"])]["h"] for n in group)
                    total_w = sum(dimensions[str(n["id"])]["w"] for n in group) + 14 * (len(group) - 1)
                    start_x = left + max(0, (right - left - total_w) / 2)
                    for index, node in enumerate(group):
                        nid = str(node["id"])
                        dim = dimensions[nid]
                        x = start_x + sum(dimensions[str(g["id"])]["w"] + 14 for g in group[:index]) + dim["w"] / 2
                        boxes[nid] = {"id": nid, "x": x, "y": cursor_y + rank_h / 2, **dim}
                    cursor_y += rank_h + 14
            else:
                for rank, group in zone_groups.items():
                    total_h = sum(dimensions[str(n["id"])]["h"] for n in group) + 14 * (len(group) - 1)
                    start_y = y + max(38, (zone_h - total_h) / 2)
                    for node in group:
                        nid = str(node["id"])
                        dim = dimensions[nid]
                        x = (zone_left + zone_right) / 2 + (rank - rank_mid) * rank_spacing
                        boxes[nid] = {"id": nid, "x": x, "y": start_y + dim["h"] / 2, **dim}
                        start_y += dim["h"] + 14
            y += zone_h
    else:
        rank_values = sorted(groups) or [0]
        max_rank = max(rank_values)
        for rank in rank_values:
            group = groups[rank]
            total_h = sum(dimensions[str(n["id"])]["h"] for n in group) + 22 * (len(group) - 1)
            total_w = sum(dimensions[str(n["id"])]["w"] for n in group) + 22 * (len(group) - 1)
            for index, node in enumerate(group):
                nid = str(node["id"])
                dim = dimensions[nid]
                if orientation == "TB":
                    x = left + (right - left - total_w) / 2 + sum(dimensions[str(g["id"])]["w"] + 22 for g in group[:index]) + dim["w"] / 2
                    y = top + (bottom - top) * (rank + 0.5) / max(1, max_rank + 1)
                else:
                    x = left + 100 + (right - left - 200) * rank / max(1, max_rank)
                    y = top + (bottom - top - total_h) / 2 + sum(dimensions[str(g["id"])]["h"] + 22 for g in group[:index]) + dim["h"] / 2
                boxes[nid] = {"id": nid, "x": x, "y": y, **dim}
    # Nodes with no stated compartment are not assigned to a scientific zone.
    # Place them conservatively and let overlap/layout checks flag any problem.
    missing_boxes = [n for n in nodes if str(n["id"]) not in boxes]
    for index, node in enumerate(missing_boxes):
        nid = str(node["id"])
        dim = dimensions[nid]
        boxes[nid] = {"id": nid, "x": left + 120 + (index % 4) * 230, "y": bottom - 40 - (index // 4) * 80, **dim}
    for node in nodes:
        nid = str(node["id"])
        if isinstance(node.get("x"), (int, float)):
            value = float(node["x"])
            boxes[nid]["x"] = left + value * (right - left) if 0 <= value <= 1 else value
        if isinstance(node.get("y"), (int, float)):
            value = float(node["y"])
            boxes[nid]["y"] = top + value * (bottom - top) if 0 <= value <= 1 else value
    overlaps = []
    ids = list(boxes)
    for i, first in enumerate(ids):
        for second in ids[i + 1:]:
            if _overlap(boxes[first], boxes[second]):
                overlaps.append([first, second])
    return boxes, zone_rects, overlaps, orientation


def _edge_points(source, target, index, orientation, lane=0):
    sx, sy, tx, ty = source["x"], source["y"], target["x"], target["y"]
    if source["id"] == target["id"]:
        top = sy - source["h"] / 2
        route_y = top - 42 - abs(lane)
        return [(sx - 22, top), (sx - 22, route_y), (sx + 22, route_y), (sx + 22, top)]
    forward = target["x"] >= source["x"] if orientation != "TB" else target["y"] >= source["y"]
    if orientation == "TB":
        if abs(ty - sy) < 5:
            start = (sx + lane, sy + source["h"] / 2)
            end = (tx + lane, ty + target["h"] / 2)
            route_y = max(start[1], end[1]) + 42 + lane
            return [start, (start[0], route_y), (end[0], route_y), end]
        if forward:
            start = (sx + lane, sy + source["h"] / 2)
            end = (tx + lane, ty - target["h"] / 2)
            middle = (start[1] + end[1]) / 2
            return [start, (start[0], middle), (end[0], middle), end]
        offset = 24 + (index % 6) * 7 + lane
        route_y = min(sy - source["h"] / 2, ty - target["h"] / 2) - offset
        return [(sx, sy - source["h"] / 2), (sx, route_y), (tx, route_y), (tx, ty - target["h"] / 2)]
    if abs(tx - sx) < 5:
        start = (sx + source["w"] / 2, sy + lane)
        end = (tx + target["w"] / 2, ty + lane)
        route_x = max(start[0], end[0]) + 42 + lane
        return [start, (route_x, start[1]), (route_x, end[1]), end]
    if forward:
        start = (sx + source["w"] / 2, sy + lane)
        end = (tx - target["w"] / 2, ty + lane)
        middle = (start[0] + end[0]) / 2
        return [start, (middle, start[1]), (middle, end[1]), end]
    offset = 24 + (index % 6) * 7 + lane
    route_y = min(sy - source["h"] / 2, ty - target["h"] / 2) - offset
    return [(sx, sy - source["h"] / 2), (sx, route_y), (tx, route_y), (tx, ty - target["h"] / 2)]


def _path_from_points(points):
    return "M " + " L ".join(f"{num(x)} {num(y)}" for x, y in points)


def _edge_label_position(points):
    segments = []
    for a, b in zip(points, points[1:]):
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        segments.append((length, a, b))
    length, a, b = max(segments, key=lambda item: item[0])
    if abs(a[1] - b[1]) < 1:
        return (a[0] + b[0]) / 2, a[1] - 10
    return a[0] + 10, (a[1] + b[1]) / 2


def _draw_nodes(builder, nodes, boxes, style):
    for node in nodes:
        nid = str(node["id"])
        box = boxes[nid]
        node_type = str(node.get("type", node.get("kind", "default"))).casefold()
        fill = node.get("fill") or style["node_colors"].get(node_type, style["node_colors"]["default"])
        stroke = node.get("stroke") or "#53657A"
        x, y, w, h = box["x"] - box["w"] / 2, box["y"] - box["h"] / 2, box["w"], box["h"]
        content = []
        if node_type in ("metabolite", "cell"):
            content.append(f'<ellipse cx="{num(box["x"])}" cy="{num(box["y"])}" rx="{num(w / 2)}" ry="{num(h / 2)}" fill="{esc(fill)}" stroke="{esc(stroke)}" stroke-width="1.4"/>')
        elif node_type == "complex":
            points = f"{num(x + 12)},{num(y)} {num(x + w - 12)},{num(y)} {num(x + w)},{num(y + h / 2)} {num(x + w - 12)},{num(y + h)} {num(x + 12)},{num(y + h)} {num(x)},{num(y + h / 2)}"
            content.append(f'<polygon points="{points}" fill="{esc(fill)}" stroke="{esc(stroke)}" stroke-width="1.4"/>')
        else:
            radius = 24 if node_type == "process" else 10
            content.append(_rect(x, y, w, h, rx=radius, fill=fill, stroke=stroke, stroke_width=1.4))
        lines = box["lines"]
        line_height = box["font_size"] + 5
        start_y = box["y"] - (len(lines) - 1) * line_height / 2
        for index, line in enumerate(lines):
            content.append(_text(box["x"], start_y + index * line_height, line, id=f"label-{nid}-{index + 1}", class_="node-label", font_size=box["font_size"], font_style="italic" if node_type == "gene" else "normal"))
        builder.add("nodes", f'<g id="node-{esc(nid)}" data-entity-id="{esc(nid)}" data-entity-type="{esc(node_type)}">' + "".join(content) + "</g>")


def _draw_edges(builder, edges, boxes, style, orientation):
    pair_members = {}
    for edge_index, edge in enumerate(edges):
        src = str(edge.get("src", edge.get("source")))
        dst = str(edge.get("dst", edge.get("target")))
        pair_members.setdefault(tuple(sorted((src, dst))), []).append(edge_index)
    lane_by_index = {}
    for members in pair_members.values():
        for position, edge_index in enumerate(members):
            lane_by_index[edge_index] = (position - (len(members) - 1) / 2) * 20
    for index, edge in enumerate(edges, 1):
        src, dst = str(edge.get("src", edge.get("source"))), str(edge.get("dst", edge.get("target")))
        if src not in boxes or dst not in boxes:
            continue
        kind = edge.get("kind")
        if kind not in EDGE_ORDER:
            continue
        eid = str(edge.get("id") or f"edge-{index}")
        color = style["colors"][kind]
        points = _edge_points(boxes[src], boxes[dst], index, orientation, lane_by_index.get(index - 1, 0))
        attrs = {"id": f"path-{eid}", "class_": "edge", "fill": "none", "stroke": color, "stroke_width": 3.2 if kind == "transport" else 2.1}
        direction = edge.get("direction") or ("bidirectional" if kind == "bind" else "forward")
        if kind == "transport":
            attrs["stroke_dasharray"] = "10 7"
        elif kind == "contain":
            attrs["stroke_dasharray"] = "3 4"
        if kind != "inhibit":
            end_marker = {"activate": "arrow-activate", "bind": "arrow-bind", "modify": "arrow-modify", "transport": "arrow-transport", "contain": "arrow-contain", "sequence": "arrow-sequence"}[kind]
            start_marker = {"activate": "arrow-activate-start", "bind": "arrow-bind-start", "modify": "arrow-modify", "transport": "arrow-transport-start", "contain": "arrow-contain", "sequence": "arrow-sequence-start"}[kind]
            if direction in ("forward", "bidirectional"):
                attrs["marker_end"] = f"url(#{end_marker})"
            if direction in ("reverse", "bidirectional"):
                attrs["marker_start"] = f"url(#{start_marker})"
        content = [_path(_path_from_points(points), **attrs)]
        if kind == "inhibit":
            bar_segments = []
            if direction in ("forward", "bidirectional"):
                bar_segments.append(("end", points[-2], points[-1]))
            if direction in ("reverse", "bidirectional"):
                bar_segments.append(("start", points[1], points[0]))
            for suffix, a, b in bar_segments:
                length = math.hypot(b[0] - a[0], b[1] - a[1]) or 1
                px, py = -(b[1] - a[1]) / length * 8, (b[0] - a[0]) / length * 8
                bar_id = f"inhibition-bar-{eid}" if suffix == "end" else f"inhibition-bar-start-{eid}"
                content.append(_line(b[0] - px, b[1] - py, b[0] + px, b[1] + py, id=bar_id, stroke=color, stroke_width=3.2, stroke_linecap="square"))
        builder.add("edges", f'<g id="edge-{esc(eid)}" data-src="{esc(src)}" data-dst="{esc(dst)}" data-kind="{esc(kind)}" data-direction="{esc(direction)}">' + "".join(content) + "</g>")
        if edge.get("label"):
            x, y = _edge_label_position(points)
            if lane_by_index.get(index - 1, 0) > 0:
                y += 30
            label = str(edge["label"])
            label_width = max(30, len(label) * 7.2 + 12)
            builder.add("labels", _rect(x - label_width / 2, y - 11, label_width, 20, id=f"edge-label-bg-{eid}", rx=4, fill="white", fill_opacity=0.94))
            builder.add("labels", _text(x, y + 1, label, id=f"edge-label-{eid}", text_anchor="middle", font_size=style["font"]["label_size"], fill=color))


def _draw_legend(builder, edges, style, language="en"):
    used = [kind for kind in EDGE_ORDER if any(e.get("kind") == kind for e in edges)]
    if not used:
        return
    x, y = 50, builder.height - 67
    builder.add("legend", _text(x, y - 20, "关系语义 / Relationship semantics" if language.startswith("zh") else "Relationship semantics", id="legend-title", font_size=12, font_weight="bold", fill="#5D6B82"))
    for kind in used:
        label = EDGE_LABELS[kind][1 if language.startswith("zh") else 0]
        color = style["colors"][kind]
        start_x = x
        dash = "10 7" if kind == "transport" else ("3 4" if kind == "contain" else None)
        attrs = {"id": f"legend-line-{kind}", "stroke": color, "stroke_width": 3 if kind == "transport" else 2.1}
        if dash:
            attrs["stroke_dasharray"] = dash
        if kind == "inhibit":
            builder.add("legend", _line(x, y, x + 48, y, **attrs))
            builder.add("legend", _line(x + 48, y - 7, x + 48, y + 7, stroke=color, stroke_width=3))
        else:
            marker = {"activate": "arrow-activate", "bind": "arrow-bind", "modify": "arrow-modify", "transport": "arrow-transport", "contain": "arrow-contain", "sequence": "arrow-sequence"}[kind]
            attrs["marker_end"] = f"url(#{marker})"
            if kind == "bind":
                attrs["marker_start"] = "url(#arrow-bind-start)"
            builder.add("legend", _line(x, y, x + 48, y, **attrs))
        builder.add("legend", _text(x + 60, y + 4, label, id=f"legend-label-{kind}", font_size=12))
        x += 145
        if x + 140 > builder.width - 30:
            x, y = 50, y + 25


def _concept_data_map(nodes, edges, panel_id=None):
    records = [
        {"element_id": str(node.get("id")), "element_type": "entity", "panel_id": panel_id, "svg_group_id": f"node-{node.get('id')}", "evidence": node.get("evidence")}
        for node in nodes
    ]
    records.extend(
        {"element_id": str(edge.get("id") or f"edge-{index}"), "element_type": "relationship", "panel_id": panel_id, "svg_group_id": f"edge-{edge.get('id') or f'edge-{index}'}", "svg_path_id": f"path-{edge.get('id') or f'edge-{index}'}", "src": edge.get("src", edge.get("source")), "dst": edge.get("dst", edge.get("target")), "kind": edge.get("kind"), "direction": edge.get("direction"), "evidence": edge.get("evidence")}
        for index, edge in enumerate(edges, 1)
    )
    return records


def render_concept(graph, font, style, panel_mode=False):
    nodes = copy.deepcopy(graph.get("nodes") or graph.get("entities") or [])
    edges = copy.deepcopy(graph.get("edges") or graph.get("relations") or [])
    for node in nodes:
        if "label" not in node and "name" in node:
            node["label"] = node["name"]
    metrics = FontMetrics(font)
    canvas = graph.get("canvas") or {}
    width = int(canvas.get("width") or style["canvas"]["width"])
    height = int(canvas.get("height") or style["canvas"]["height"])
    dimensions = _node_dimensions(nodes, metrics, style)
    if not canvas.get("height") and nodes:
        ranks = _ranks(nodes, edges)
        zones = _zones_for(graph, nodes)
        if zones:
            orientation = (graph.get("layout") or {}).get("orientation", graph.get("orientation", "LR")).upper()
            required = sum(_zone_demand(zone, nodes, ranks, dimensions, orientation) for zone in zones)
        else:
            required = max((sum(dimensions[str(n["id"])]["h"] + 22 for n in nodes if ranks[str(n["id"])] == rank) for rank in set(ranks.values())), default=0)
        title_space = style["canvas"]["title_height"] if graph.get("title") else 30
        margin = float(canvas.get("margin") or style["canvas"]["margin"])
        height = max(520, int(required + title_space + style["canvas"]["legend_height"] + 2 * margin))
    builder = SVGBuilder(width, height, graph.get("title"), font["family"])
    if not panel_mode:
        builder.add("background", _rect(0, 0, width, height, id="canvas-background", fill=style["colors"]["background"]))
    if graph.get("title") and not panel_mode:
        builder.add("labels", _text(width / 2, 54, graph["title"], id="figure-heading", text_anchor="middle", font_size=style["font"]["title_size"], font_weight="bold"))
    boxes, zones, overlaps, orientation = _layout(graph, nodes, edges, dimensions, width, height, style)
    for zone in zones:
        builder.add("zones", _rect(zone["x"], zone["y"], zone["w"], zone["h"], id=f"zone-{zone['id']}", rx=12, fill=zone.get("fill", "#F7F9FC"), stroke="#D6DEE8", stroke_width=1.1))
        builder.add("zones", _text(zone["x"] + 14, zone["y"] + 24, zone["label"], id=f"zone-label-{zone['id']}", font_size=14, font_weight="bold", fill="#5D6B82"))
    _draw_edges(builder, edges, boxes, style, orientation)
    _draw_nodes(builder, nodes, boxes, style)
    if not panel_mode:
        _draw_legend(builder, edges, style, str(graph.get("language", "en")))
    annotations = graph.get("annotations") or []
    for index, annotation in enumerate(annotations, 1):
        text = str(annotation.get("text", ""))
        x = float(annotation.get("x", 50))
        y = float(annotation.get("y", height - 110 - (index - 1) * 22))
        builder.add("annotations", _text(x, y, text, id=str(annotation.get("id") or f"annotation-{index}"), font_size=12, fill="#5D6B82"))
    overflows = []
    for nid, box in boxes.items():
        if box["x"] - box["w"] / 2 < 0 or box["x"] + box["w"] / 2 > width or box["y"] - box["h"] / 2 < 0 or box["y"] + box["h"] / 2 > height:
            overflows.append(nid)
    metadata = {"canvas": {"width": width, "height": height}, "nodes": boxes, "overlaps": overlaps, "overflows": overflows, "data_map": _concept_data_map(nodes, edges), "renderer": "layered_relationship_svg"}
    return builder.render(), metadata, []


def _panel_safe(value):
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", str(value)).strip("-") or "panel"


def render_concept_panels(graph, font, style):
    panels = list(graph.get("panels") or [])
    canvas = graph.get("canvas") or {}
    width = int(canvas.get("width") or 1600)
    columns = min(len(panels), int((graph.get("layout") or {}).get("columns") or (2 if len(panels) <= 4 else 3)))
    columns = max(1, columns)
    row_count = math.ceil(len(panels) / columns)
    margin = float(canvas.get("margin") or style["canvas"]["margin"])
    gap, header_h = 24.0, 38.0
    title_h = style["canvas"]["title_height"] if graph.get("title") else 30
    legend_h = style["canvas"]["legend_height"]
    panel_w = (width - 2 * margin - (columns - 1) * gap) / columns
    panel_style = copy.deepcopy(style)
    panel_style["canvas"]["legend_height"] = 0
    panel_style["canvas"]["title_height"] = 30
    prepared = []
    for index, panel in enumerate(panels, 1):
        pid = str(panel.get("id") or f"panel-{index}")
        safe_pid = _panel_safe(pid)
        local_zones = copy.deepcopy(panel.get("zones") or [])
        zone_map = {str(zone.get("id")): f"{safe_pid}-{zone.get('id')}" for zone in local_zones}
        for zone in local_zones:
            zone["id"] = zone_map[str(zone.get("id"))]
        local_nodes = copy.deepcopy(panel.get("nodes") or panel.get("entities") or [])
        for node in local_nodes:
            zone = node.get("zone") or node.get("compartment")
            if zone and str(zone) in zone_map:
                node["zone"] = zone_map[str(zone)]
        sub = {
            "kind": graph.get("kind") or graph.get("diagram_type") or "schematic",
            "language": graph.get("language", "en"), "canvas": {"width": int(panel_w)},
            "layout": copy.deepcopy(panel.get("layout") or graph.get("layout") or {}),
            "nodes": local_nodes, "edges": copy.deepcopy(panel.get("edges") or panel.get("relations") or []),
            "zones": local_zones, "annotations": copy.deepcopy(panel.get("annotations") or []),
        }
        svg_text, metadata, _ = render_concept(sub, font, panel_style, panel_mode=True)
        prepared.append({"panel": panel, "pid": pid, "safe": safe_pid, "sub": sub, "svg": svg_text, "metadata": metadata})
    if canvas.get("height"):
        height = int(canvas["height"])
        available = height - 2 * margin - title_h - legend_h - (row_count - 1) * gap
        content_h = max(140, available / row_count - header_h)
        row_heights = [content_h + header_h] * row_count
        for item in prepared:
            item["sub"]["canvas"]["height"] = int(content_h)
            item["svg"], item["metadata"], _ = render_concept(item["sub"], font, panel_style, panel_mode=True)
    else:
        row_heights = []
        for row in range(row_count):
            natural = max(prepared[index]["metadata"]["canvas"]["height"] for index in range(row * columns, min((row + 1) * columns, len(prepared))))
            row_heights.append(natural + header_h)
        height = max(520, int(2 * margin + title_h + legend_h + sum(row_heights) + (row_count - 1) * gap))
    builder = SVGBuilder(width, height, graph.get("title"), font["family"])
    builder.add("background", _rect(0, 0, width, height, id="canvas-background", fill=style["colors"]["background"]))
    if graph.get("title"):
        builder.add("labels", _text(width / 2, 54, graph["title"], id="figure-heading", text_anchor="middle", font_size=style["font"]["title_size"], font_weight="bold"))
    all_boxes, overlaps, overflows = {}, [], []
    ET.register_namespace("", "http://www.w3.org/2000/svg")
    for index, item in enumerate(prepared):
        panel, pid, safe_pid = item["panel"], item["pid"], item["safe"]
        col, row = index % columns, index // columns
        x = margin + col * (panel_w + gap)
        y = margin + title_h + sum(row_heights[:row]) + row * gap
        content_y = y + header_h
        builder.add("zones", _rect(x, y, panel_w, row_heights[row], id=f"panel-background-{safe_pid}", rx=12, fill="#FFFFFF", stroke="#CBD5E1", stroke_width=1.1))
        label = str(panel.get("label") or chr(65 + index))
        title = str(panel.get("title") or "")
        builder.add("labels", _text(x + 14, y + 25, label, id=f"panel-label-{safe_pid}", font_size=19, font_weight="bold"))
        if title:
            builder.add("labels", _text(x + 46, y + 24, title, id=f"panel-title-{safe_pid}", font_size=16, font_weight="bold"))
        root = ET.fromstring(item["svg"])
        for layer in list(root):
            layer_id = layer.get("id", "")
            if not layer_id.startswith("layer-"):
                continue
            content = "".join(ET.tostring(child, encoding="unicode") for child in list(layer))
            if content:
                builder.add(layer_id[6:], f'<g id="panel-{safe_pid}-{layer_id[6:]}" transform="translate({num(x)} {num(content_y)})">{content}</g>')
        for nid, box in item["metadata"].get("nodes", {}).items():
            all_boxes[nid] = {**box, "x": box["x"] + x, "y": box["y"] + content_y}
        overlaps.extend(item["metadata"].get("overlaps") or [])
        overflows.extend(f"{pid}:{value}" for value in item["metadata"].get("overflows") or [])
    top_edges = copy.deepcopy(graph.get("edges") or graph.get("relations") or [])
    orientation = (graph.get("layout") or {}).get("orientation", "LR").upper()
    if top_edges:
        _draw_edges(builder, top_edges, all_boxes, style, orientation)
    panel_edges = [edge for panel in panels for edge in (panel.get("edges") or panel.get("relations") or [])]
    _draw_legend(builder, top_edges + panel_edges, style, str(graph.get("language", "en")))
    for index, annotation in enumerate(graph.get("annotations") or [], 1):
        x = float(annotation.get("x", margin))
        y = float(annotation.get("y", height - 110 - index * 22))
        builder.add("annotations", _text(x, y, str(annotation.get("text", "")), id=str(annotation.get("id") or f"annotation-{index}"), font_size=12, fill="#5D6B82"))
    element_map = []
    for index, panel in enumerate(panels, 1):
        pid = str(panel.get("id") or f"panel-{index}")
        element_map.extend(_concept_data_map(panel.get("nodes") or panel.get("entities") or [], panel.get("edges") or panel.get("relations") or [], pid))
    element_map.extend(_concept_data_map([], top_edges))
    metadata = {"canvas": {"width": width, "height": height}, "nodes": all_boxes, "overlaps": overlaps, "overflows": overflows, "data_map": element_map, "renderer": "layered_relationship_svg_panels"}
    return builder.render(), metadata, []


def _find_by_id(root, target):
    for element in root.iter():
        if element.get("id") == target:
            return element
    return None


def _parse_inline_style(value):
    declarations = {}
    for declaration in str(value or "").split(";"):
        if ":" not in declaration:
            continue
        name, content = declaration.split(":", 1)
        name, content = name.strip(), content.strip()
        if name:
            declarations[name] = content
    return declarations


def _serialize_inline_style(declarations):
    return "; ".join(f"{name}: {value}" for name, value in declarations.items())


def _svg_local_tag(element):
    return element.tag.rsplit("}", 1)[-1] if isinstance(element.tag, str) else ""


def _css_declarations(value):
    """Return the winning declaration for each property in one declaration block."""
    declarations = {}
    for order, declaration in enumerate(str(value or "").split(";")):
        if ":" not in declaration:
            continue
        name, content = declaration.split(":", 1)
        name, content = name.strip().lower(), content.strip()
        if not name:
            continue
        important = bool(re.search(r"!\s*important\s*$", content, flags=re.I))
        content = re.sub(r"\s*!\s*important\s*$", "", content, flags=re.I).strip()
        previous = declarations.get(name)
        if previous is None or important or not previous["important"]:
            declarations[name] = {"value": content, "important": important, "order": order}
    return declarations


def _simple_css_selector(selector):
    identifier = r"[^\s#.>+~:\[\],]+"
    match = re.fullmatch(r"#(" + identifier + r")", selector)
    if match:
        return "id", match.group(1), (0, 1, 0, 0)
    match = re.fullmatch(r"\.(" + identifier + r")", selector)
    if match:
        return "class", match.group(1), (0, 0, 1, 0)
    if re.fullmatch(r"[A-Za-z_][\w.-]*", selector):
        return "tag", selector.lower(), (0, 0, 0, 1)
    if selector == "*":
        return "universal", "*", (0, 0, 0, 0)
    return None


def _read_svg_stylesheets(root):
    """Read only flat #id/.class/tag rules; retain uncertainty for other CSS."""
    rules, errors = [], []
    for style_index, element in enumerate((e for e in root.iter() if _svg_local_tag(e) == "style"), 1):
        css = re.sub(r"/\*.*?\*/", "", "".join(element.itertext()), flags=re.S)
        cursor = 0
        for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", css, flags=re.S):
            skipped = css[cursor:match.start()].strip()
            if skipped:
                errors.append(f"style[{style_index}]: unsupported CSS near {skipped[:60]!r}")
            selector_group, body = match.group(1), match.group(2)
            declarations = _css_declarations(body)
            for selector in selector_group.split(","):
                selector = selector.strip()
                if not selector:
                    continue
                rules.append({
                    "selector": selector,
                    "simple": _simple_css_selector(selector),
                    "declarations": declarations,
                    "order": len(rules),
                })
            cursor = match.end()
        trailing = css[cursor:].strip()
        if trailing:
            errors.append(f"style[{style_index}]: unsupported CSS near {trailing[:60]!r}")
    return rules, errors


def _rule_matches(target, rule):
    simple = rule["simple"]
    if simple is None:
        return False
    kind, value, _ = simple
    if kind == "id":
        return target.get("id") == value
    if kind == "class":
        return value in (target.get("class") or "").split()
    if kind == "tag":
        return _svg_local_tag(target).lower() == value
    return kind == "universal"


def _unsupported_selector_may_match(target, selector):
    """Safely rule out some non-matches; otherwise leave the cascade uncertain."""
    compound = re.split(r"[\s>+~]+", selector.strip())[-1]
    if not compound:
        return False
    ids = re.findall(r"#([\w.-]+)", compound)
    if ids and (len(set(ids)) > 1 or target.get("id") not in ids):
        return False
    classes = re.findall(r"\.([\w.-]+)", compound)
    if classes and not set(classes).issubset(set((target.get("class") or "").split())):
        return False
    tag = re.match(r"^([A-Za-z_][\w.-]*)", compound)
    if tag and _svg_local_tag(target).lower() != tag.group(1).lower():
        return False
    return True


def _computed_svg_style(target, name, rules, stylesheet_errors):
    """Compute one target-local CSS property without applying inherited styles."""
    name = name.lower()
    candidates, uncertainty = [], list(stylesheet_errors)
    presentation = target.get(name)
    if presentation is not None:
        candidates.append({
            "value": presentation.strip(), "important": False,
            "specificity": (0, 0, 0, 0), "order": -1, "origin": "presentation",
        })
    for rule in rules:
        declaration = rule["declarations"].get(name)
        if declaration is None:
            continue
        if rule["simple"] is None:
            if _unsupported_selector_may_match(target, rule["selector"]):
                uncertainty.append(f"unsupported selector {rule['selector']!r}")
            continue
        if _rule_matches(target, rule):
            candidates.append({
                "value": declaration["value"], "important": declaration["important"],
                "specificity": rule["simple"][2], "order": rule["order"],
                "origin": f"stylesheet {rule['selector']}",
            })
    inline = _css_declarations(target.get("style")).get(name)
    if inline is not None:
        candidates.append({
            "value": inline["value"], "important": inline["important"],
            "specificity": (1, 0, 0, 0), "order": 1000000 + inline["order"],
            "origin": "inline",
        })
    winner = max(candidates, key=lambda item: (item["important"], item["specificity"], item["order"])) if candidates else None
    return {
        "value": winner["value"] if winner else None,
        "important": winner["important"] if winner else False,
        "origin": winner["origin"] if winner else None,
        "confirmed": not uncertainty,
        "uncertainty": list(dict.fromkeys(uncertainty)),
    }


def _semantic_svg_tag(element):
    if isinstance(element.tag, str):
        return element.tag
    if element.tag is ET.Comment:
        return "#comment"
    if element.tag is ET.ProcessingInstruction:
        return "#processing-instruction"
    return str(element.tag)


def _semantic_svg_snapshot(root, ignored_ids):
    """Snapshot source IDs while masking explicitly editable/removable subtrees."""
    def node(element):
        children = tuple(
            node(child) for child in list(element)
            if child.get("id") not in ignored_ids
        )
        return (
            _semantic_svg_tag(element), tuple(sorted(element.attrib.items())),
            element.text, element.tail, children,
        )

    snapshot = {}
    for element in root.iter():
        source_id = element.get("id")
        if source_id:
            snapshot[source_id] = {
                "attributes": dict(element.attrib), "text": element.text,
                "tail": element.tail, "subtree": node(element),
            }
    return snapshot


def _semantic_digest(value):
    return hashlib.sha256(repr(value).encode("utf-8")).hexdigest()


def apply_svg_edits(graph, font, style):
    edit = graph.get("edit") or {}
    source = Path(edit.get("source_svg") or graph.get("source_svg") or "")
    if not source.is_absolute():
        source = Path(graph.get("case_dir", ".")) / source
    source = source.resolve()
    original_bytes = source.read_bytes()
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
    root = ET.fromstring(original_bytes, parser=parser)
    original_root = copy.deepcopy(root)
    parent_map = {child: parent for parent in root.iter() for child in parent}
    original_ids = {e.get("id") for e in root.iter() if e.get("id")}
    operation_targets = {
        str(operation.get("target") or operation.get("target_id"))
        for operation in (edit.get("operations") or [])
        if operation.get("target") or operation.get("target_id")
    }
    stylesheet_rules, stylesheet_errors = _read_svg_stylesheets(root)
    visual_css_attributes = {
        "fill", "stroke", "stroke-width", "opacity", "transform",
        "font-size", "font-style", "font-weight", "visibility",
    }
    removed_ids = set()
    change_log, errors = [], []
    unexpected_diffs, effective_styles, text_run_errors = [], [], []
    for index, operation in enumerate(edit.get("operations") or [], 1):
        op = operation.get("op") or operation.get("action")
        target_id = operation.get("target") or operation.get("target_id")
        oid = str(operation.get("id") or f"operation-{index}")
        target = _find_by_id(root, target_id)
        if target is None:
            errors.append(f"{oid}: target id '{target_id}' not found")
            continue
        before = ET.tostring(target, encoding="unicode")
        if op in ("set_text", "rename"):
            value = str(operation.get("value", operation.get("text", "")))
            if _svg_local_tag(target) not in ("text", "tspan"):
                errors.append(f"{oid}: set_text target '{target_id}' must be a text/tspan element; target the exact child text ID")
                continue
            child_runs = [
                element for element in target.iter()
                if element is not target and _svg_local_tag(element) in ("text", "tspan")
            ]
            if child_runs and not operation.get("whole_text"):
                message = (
                    f"{oid}: set_text target '{target_id}' has child text runs; "
                    "target the exact run ID or explicitly set whole_text=true to edit only the parent's own text"
                )
                text_run_errors.append(message)
                errors.append(message)
                continue
            old = target.text or ""
            target.text = value
            change = {
                "operation": oid, "target": target_id, "op": "set_text",
                "before": old, "after": value, "whole_text": bool(operation.get("whole_text")),
            }
            if target.text != value:
                errors.append(f"{oid}: set_text postcondition failed for '{target_id}'")
        elif op in ("set_attribute", "set_style", "move", "remove"):
            if op == "set_style":
                attributes = operation.get("attributes") or operation.get("style") or {}
                if not isinstance(attributes, dict):
                    errors.append(f"{oid}: set_style requires an attributes/style object")
                    continue
            elif op == "set_attribute":
                attributes = {operation.get("name"): operation.get("value")}
            elif op == "move":
                dx, dy = float(operation.get("dx", 0)), float(operation.get("dy", 0))
                current_transform = _computed_svg_style(target, "transform", stylesheet_rules, stylesheet_errors)
                if not current_transform["confirmed"]:
                    errors.append(f"{oid}: unable to confirm effective transform before move: {current_transform['uncertainty']}")
                    continue
                previous = (current_transform["value"] or target.get("transform") or "").strip()
                attributes = {"transform": (previous + f" translate({num(dx)} {num(dy)})").strip()}
            else:
                parent = parent_map.get(target)
                if parent is None:
                    errors.append(f"{oid}: cannot remove SVG root")
                    continue
                removed_ids.update(e.get("id") for e in target.iter() if e.get("id"))
                parent.remove(target)
                if _find_by_id(root, target_id) is not None:
                    errors.append(f"{oid}: remove postcondition failed for '{target_id}'")
                change_log.append({"file": "figure.svg", "operation": oid, "target": target_id, "op": "remove", "reason": "task-directed source-preserving edit"})
                continue
            allowed = {"fill", "stroke", "stroke-width", "opacity", "transform", "x", "y", "dx", "dy", "width", "height", "font-size", "font-style", "font-weight", "d", "visibility"}
            applied = {}
            for name, value in attributes.items():
                if name not in allowed:
                    errors.append(f"{oid}: attribute '{name}' is not allowed")
                    continue
                old = target.get(name)
                if op == "set_style" or (op == "set_attribute" and name in visual_css_attributes) or (op == "move" and name == "transform"):
                    before_effective = _computed_svg_style(target, name, stylesheet_rules, stylesheet_errors)
                    style_declarations = _parse_inline_style(target.get("style"))
                    old_css = style_declarations.get(name)
                    requested = str(value).strip()
                    explicit_important = bool(re.search(r"!\s*important\s*$", requested, flags=re.I))
                    css_value = re.sub(r"\s*!\s*important\s*$", "", requested, flags=re.I).strip()
                    old_inline = _css_declarations(target.get("style")).get(name)
                    keep_important = explicit_important or bool(old_inline and old_inline["important"]) or bool(stylesheet_errors)
                    for rule in stylesheet_rules:
                        declaration = rule["declarations"].get(name)
                        if not declaration or not declaration["important"]:
                            continue
                        if _rule_matches(target, rule) or (
                            rule["simple"] is None and _unsupported_selector_may_match(target, rule["selector"])
                        ):
                            keep_important = True
                            break
                    attribute_value = css_value
                    final_css_value = css_value + (" !important" if keep_important else "")
                    style_declarations[name] = final_css_value
                    target.set(name, attribute_value)
                    target.set("style", _serialize_inline_style(style_declarations))
                    after_effective = _computed_svg_style(target, name, stylesheet_rules, stylesheet_errors)
                    normalized_requested = re.sub(r"\s+", " ", css_value).strip()
                    normalized_computed = re.sub(r"\s+", " ", after_effective["value"] or "").strip()
                    confirmed = after_effective["confirmed"] and normalized_computed == normalized_requested
                    effective_styles.append({
                        "operation": oid, "target": target_id, "property": name,
                        "before": before_effective["value"], "after": after_effective["value"],
                        "before_origin": before_effective["origin"], "after_origin": after_effective["origin"],
                        "important": after_effective["important"], "confirmed": confirmed,
                    })
                    applied[name] = {"before": old, "after": attribute_value, "style_before": old_css, "style_after": final_css_value}
                    if target.get(name) != attribute_value or _parse_inline_style(target.get("style")).get(name) != final_css_value:
                        errors.append(f"{oid}: {op} postcondition failed for '{name}'")
                    if not after_effective["confirmed"]:
                        detail = "; ".join(after_effective["uncertainty"]) or "unknown CSS cascade"
                        errors.append(f"{oid}: unable to confirm effective style for '{name}': {detail}")
                    elif normalized_computed != normalized_requested:
                        errors.append(
                            f"{oid}: {op} effective style postcondition failed for '{name}': "
                            f"requested {css_value!r}, computed {after_effective['value']!r}"
                        )
                else:
                    target.set(name, str(value))
                    applied[name] = {"before": old, "after": str(value)}
                    if target.get(name) != str(value):
                        errors.append(f"{oid}: {op} postcondition failed for '{name}'")
            change = {"operation": oid, "target": target_id, "op": op, "attributes": applied}
        else:
            errors.append(f"{oid}: unsupported operation '{op}'")
            continue
        change.update({"file": "figure.svg", "reason": "task-directed source-preserving edit", "before_xml_sha256": hashlib.sha256(before.encode()).hexdigest(), "after_xml_sha256": hashlib.sha256(ET.tostring(target, encoding="unicode").encode()).hexdigest() if target in list(root.iter()) else None})
        change_log.append(change)

    ignored_ids = operation_targets | removed_ids
    before_snapshot = _semantic_svg_snapshot(original_root, ignored_ids)
    after_snapshot = _semantic_svg_snapshot(root, ignored_ids)
    for source_id in sorted(original_ids - ignored_ids):
        before_semantic = before_snapshot.get(source_id)
        after_semantic = after_snapshot.get(source_id)
        if after_semantic is None:
            unexpected_diffs.append({"id": source_id, "change": "missing"})
            continue
        changes = {}
        for field in ("attributes", "text", "tail"):
            if before_semantic[field] != after_semantic[field]:
                changes[field] = {"before": before_semantic[field], "after": after_semantic[field]}
        if before_semantic["subtree"] != after_semantic["subtree"]:
            changes["subtree"] = {
                "before_sha256": _semantic_digest(before_semantic["subtree"]),
                "after_sha256": _semantic_digest(after_semantic["subtree"]),
            }
        if changes:
            unexpected_diffs.append({"id": source_id, "changes": changes})

    ET.register_namespace("", "http://www.w3.org/2000/svg")
    svg_text = ET.tostring(root, encoding="unicode", xml_declaration=False)
    output_ids = {e.get("id") for e in root.iter() if e.get("id")}
    missing_source_ids = sorted(original_ids - removed_ids - output_ids)
    metadata = {
        "canvas": {"width": root.get("width"), "height": root.get("height")},
        "nodes": {}, "overlaps": [], "overflows": [], "data_map": [],
        "renderer": "source_preserving_svg_edit",
        "source_sha256": hashlib.sha256(original_bytes).hexdigest(),
        "edit_errors": errors, "source_path": str(source),
        "preserved_ids": sorted(output_ids), "missing_source_ids": missing_source_ids,
        "unexpected_diffs": unexpected_diffs,
        "effective_styles": effective_styles,
        "text_run_errors": text_run_errors,
        "raster_replacement_added": any(_svg_local_tag(e) == "image" for e in root.iter()) and not any(_svg_local_tag(e) == "image" for e in original_root.iter()),
    }
    return svg_text, metadata, change_log


def render_graph(graph, font, style):
    kind = graph.get("kind") or graph.get("diagram_type") or "schematic"
    if kind == "edit":
        return apply_svg_edits(graph, font, style)
    if kind == "chart":
        from .chart import render_chart
        return render_chart(graph, font, style)
    if graph.get("panels"):
        return render_concept_panels(graph, font, style)
    return render_concept(graph, font, style)
