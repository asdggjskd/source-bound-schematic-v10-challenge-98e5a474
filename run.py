#!/usr/bin/env python3
"""Single-case entry point for source-bound editable scientific figures."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
from importlib import metadata as importlib_metadata
import json
import os
from pathlib import Path
import platform
import shutil
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import caseio, chartbind, evidence, export, extract, verify
from lib.fonts import discover_font
from lib.svg import render_graph

MISSING = object()


def dump_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def environment_probe(font=None):
    modules = ("PIL", "fontTools", "cairosvg", "fitz", "pymupdf", "matplotlib", "lxml", "yaml", "jsonschema", "pandas", "numpy", "openpyxl")
    commands = ("libreoffice", "soffice", "pdftotext", "pdftoppm", "pdffonts", "rsvg-convert", "fc-list", "tesseract")
    versions = {}
    for distribution in ("Pillow", "fonttools", "CairoSVG", "PyMuPDF", "matplotlib", "lxml", "PyYAML", "jsonschema", "pandas", "numpy", "openpyxl"):
        try:
            versions[distribution] = importlib_metadata.version(distribution)
        except importlib_metadata.PackageNotFoundError:
            versions[distribution] = None
    code_files = [ROOT / "run.py", ROOT / "SKILL.md"] + sorted((ROOT / "lib").glob("*.py")) + sorted((ROOT / "schema").glob("*.json")) + sorted((ROOT / "templates").glob("*.json"))
    code_hash = hashlib.sha256()
    for path in code_files:
        if path.is_file():
            code_hash.update(path.relative_to(ROOT).as_posix().encode("utf-8") + b"\0" + path.read_bytes())
    return {
        "python": sys.version,
        "platform": platform.platform(),
        "modules": {name: bool(importlib.util.find_spec(name)) for name in modules},
        "module_versions": versions,
        "code_sha256": code_hash.hexdigest(),
        "commands": {name: shutil.which(name) for name in commands},
        "selected_font": font,
        "cwd": os.getcwd(),
    }


def base_result(case_id, parse_status="ok"):
    return {
        "case_id": str(case_id),
        "parse": {"status": parse_status, "notes": []},
        "case_status": "incomplete",
        "artifact": {},
        "evidence": [],
        "verification": [],
        "change_log": [],
        "missing_information": [],
        "uncertainty": [],
    }


def _expected_type(field):
    value = field.get("type")
    if isinstance(value, list):
        return next((v for v in value if v != "null"), None)
    return value


def _coerce(value, field):
    expected = _expected_type(field)
    if expected == "string" and isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    if expected == "array" and not isinstance(value, list):
        return [value]
    if expected == "object" and isinstance(value, str):
        return {"path": value}
    return value


def _contract_value(key, field, result, graph):
    normalized = key.casefold().replace("-", "_").replace(" ", "_")
    if field.get("const") is not None and not str(field["const"]).lower().endswith((".svg", ".pdf", ".png")):
        return field["const"]
    artifact = result.get("artifact") or {}
    if normalized in ("case_id", "input_id"):
        return result["case_id"]
    if normalized in ("parse", "parse_result"):
        return result["parse"]
    if normalized == "parse_status":
        return result["parse"]["status"]
    if normalized in ("case_status", "status", "state"):
        return result["case_status"]
    if normalized in ("artifact", "main_result", "output", "outputs"):
        return artifact
    if normalized == "artifacts":
        return artifact if _expected_type(field) == "object" else [artifact.get("editable_source")] + artifact.get("exports", [])
    if normalized in ("editable_source", "editable_svg", "svg", "svg_path", "figure_svg", "source_file"):
        return artifact.get("editable_source", MISSING)
    if normalized in ("exports", "export_files", "rendered_exports"):
        return artifact.get("exports", MISSING)
    if normalized in ("pdf", "pdf_path", "figure_pdf"):
        return next((p for p in artifact.get("exports", []) if p.endswith(".pdf")), MISSING)
    if normalized in ("png", "png_path", "figure_png", "preview", "preview_path"):
        return artifact.get("preview", MISSING)
    if normalized in ("evidence", "sources", "source_locations", "citations", "provenance"):
        return result.get("evidence", MISSING)
    if normalized in ("verification", "checks", "validation", "validation_results"):
        return result.get("verification", MISSING)
    if normalized in ("change_log", "changes", "modifications", "modification_record"):
        return result.get("change_log", MISSING)
    if normalized in ("missing_information", "missing"):
        return result.get("missing_information", MISSING)
    if normalized in ("uncertainty", "uncertainties"):
        return result.get("uncertainty", MISSING)
    if normalized in ("data_map", "data_mapping"):
        return graph.get("_data_map", MISSING)
    if normalized in ("entities", "entity_list"):
        return graph.get("_entities_export") or graph.get("nodes") or graph.get("entities") or MISSING
    if normalized in ("relations", "relationships", "edges"):
        return graph.get("_relations_export") or graph.get("edges") or graph.get("relations") or MISSING
    if normalized in ("panels", "panel_list"):
        return graph.get("panels") if "panels" in graph else MISSING
    if normalized in ("graph", "intermediate_representation"):
        return "graph.json"
    contract_values = graph.get("contract_values") or {}
    if key in contract_values and contract_values[key] not in (None, "", [], {}):
        return contract_values[key]
    return MISSING


def apply_contract(result, contract, graph):
    missing = []
    compliance = []
    for field in caseio.contract_fields(contract):
        key = field["key"]
        value = _contract_value(key, field, result, graph)
        if value is MISSING:
            reason = "No source-bound value was supplied for this organizer-defined field; add graph.contract_values only when supported by actual outputs."
            value = {"missing_information": {"field": key, "reason": reason}}
            if field.get("required", True):
                missing.append({"field": key, "reason": reason})
        else:
            value = _coerce(value, field)
            if field.get("required", True) and isinstance(value, dict) and "missing_information" in value:
                detail = value.get("missing_information")
                reason = detail.get("reason", "Required field contains missing_information.") if isinstance(detail, dict) else str(detail)
                missing.append({"field": key, "reason": reason})
        result[key] = value
        compliance.append({"field": key, "filled": not (isinstance(value, dict) and "missing_information" in value), "required": field.get("required", True)})
    result["contract_compliance"] = compliance
    return missing


def update_status_aliases(result, contract):
    for field in caseio.contract_fields(contract):
        normalized = field["key"].casefold().replace("-", "_").replace(" ", "_")
        if normalized in ("status", "state", "case_status"):
            result[field["key"]] = _coerce(result["case_status"], field)


def mirror_early_result(result_path, result, contract, graph):
    missing = apply_contract(result, contract, graph or {})
    known = {(item.get("field"), item.get("reason")) for item in result.get("missing_information", [])}
    for item in missing:
        if (item["field"], item["reason"]) not in known:
            result["missing_information"].append(item)
    update_status_aliases(result, contract)
    _write_result(result_path, result)


def _brief(graph, manifest, names):
    return {
        "case_id": manifest["case_id"],
        "diagram_type": graph.get("kind") or graph.get("diagram_type") or "schematic",
        "title": graph.get("title"),
        "language": graph.get("language", "en"),
        "canvas": graph.get("canvas") or {"width": 1400, "height": 900},
        "export": {"formats": ["svg", "pdf", "png"], "dpi": (graph.get("export") or {}).get("dpi", 200), "color_space": "RGB"},
        "filenames": names,
        "source_versions": [{"name": f["name"], "sha256": f["sha256"]} for f in manifest.get("files", [])],
    }


def _write_result(path, result):
    dump_json(path, result)


def run(args):
    case_path = Path(args.case).resolve()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    result_path = out / "result.json"
    case_id = case_path.stem
    result = base_result(case_id, "failed")
    contract, graph = None, {}
    started = time.monotonic()
    deadline = started + 840
    try:
        case = caseio.read_json(case_path)
        case_id = caseio.case_identifier(case, case_path)
        result = base_result(case_id, "ok")
        contract = caseio.find_contract(case)
        if contract is None:
            result["missing_information"].append({"field": "output_contract", "reason": "case.json has no output_contract/contract/contracts/spec."})
        task_path = Path(args.task).resolve() if args.task else None
        work_dir = Path("/app/work") if Path("/app/work").is_dir() else out.parent / "work"
        work_dir.mkdir(parents=True, exist_ok=True)
        manifest = caseio.prepare_materials(case, case_path, task_path, deadline=deadline, work_dir=work_dir)
        dump_json(out / "materials.json", manifest)
        if manifest.get("errors"):
            result["parse"]["status"] = "partial"
            result["parse"]["notes"].extend(manifest["errors"])
        graph_text = json.dumps(case.get("graph") or {}, ensure_ascii=False)
        font = discover_font(graph_text, (case.get("graph") or {}).get("font"))
        dump_json(out / "probe.json", environment_probe(font))
        _write_result(result_path, result)
        blocking_material_errors = [e for e in manifest.get("errors", []) if e.get("error") in ("Referenced input file not found.", "No usable source material was located.")]
        for item in blocking_material_errors:
            reason = f"Referenced input file not found: {item.get('source')}" if item.get("error") == "Referenced input file not found." else "No usable source material was located."
            result["missing_information"].append({"field": "materials", "reason": reason})
        if args.prepare:
            result["missing_information"].append({"field": "graph.json", "reason": "Preparation complete; scientific graph extraction and final rendering have not yet been performed."})
            mirror_early_result(result_path, result, contract, graph)
            return result
        if blocking_material_errors:
            result["case_status"] = "blocked"
            mirror_early_result(result_path, result, contract, graph)
            return result
        if time.monotonic() >= deadline:
            result["case_status"] = "incomplete"
            result["missing_information"].append({"field": "runtime", "reason": "Internal time budget exhausted during material preparation; partial outputs were preserved."})
            mirror_early_result(result_path, result, contract, graph)
            return result
        graph = None
        if args.graph:
            graph_path = Path(args.graph).resolve()
            graph = caseio.read_json(graph_path)
        else:
            default_graph = Path("/app/work/graph.json")
            if default_graph.is_file():
                graph = caseio.read_json(default_graph)
            else:
                graph = extract.extract_graph(case, manifest)
        if not isinstance(graph, dict) or not graph:
            result["case_status"] = "blocked"
            result["missing_information"].append({"field": "graph.json", "reason": "No Agent-curated or explicitly extractable source-bound graph is available."})
            mirror_early_result(result_path, result, contract, graph or {})
            return result
        graph["case_dir"] = str(case_path.parent)
        binding_audit, binding_errors = chartbind.compile_chart_bindings(graph, manifest)
        graph["_binding_audit"] = binding_audit
        names = caseio.requested_filenames(contract, graph)
        protected_paths = {case_path.resolve()}
        if task_path is not None:
            protected_paths.add(task_path.resolve())
        if args.graph:
            protected_paths.add(Path(args.graph).resolve())
        protected_paths.update(Path(file["path"]).resolve() for file in manifest.get("files", []) if file.get("path"))
        edit_source = (graph.get("edit") or {}).get("source_svg") or graph.get("source_svg")
        if edit_source:
            source_path = Path(edit_source)
            protected_paths.add((source_path if source_path.is_absolute() else case_path.parent / source_path).resolve())
        for name in set(names.values()):
            target = out / name
            if target.resolve() in protected_paths:
                result["case_status"] = "blocked"
                result["missing_information"].append({"field": "output_path", "reason": f"Refusing to overwrite protected input: {target.name}"})
                mirror_early_result(result_path, result, contract, graph)
                return result
            if target.is_file():
                target.unlink()
        dump_json(out / "brief.json", _brief(graph, manifest, names))
        dump_json(out / "graph.json", graph)
        if graph.get("panels") and (graph.get("kind") or graph.get("diagram_type")) != "chart":
            nodes = []
            edges = []
            for panel_index, panel in enumerate(graph.get("panels") or [], 1):
                pid = str(panel.get("id") or f"panel-{panel_index}")
                nodes.extend({**node, "panel_id": pid, "scope": "panel_local"} for node in (panel.get("nodes") or panel.get("entities") or []))
                edges.extend({**edge, "panel_id": pid, "scope": "panel_local"} for edge in (panel.get("edges") or panel.get("relations") or []))
            edges.extend({**edge, "scope": "cross_panel"} for edge in (graph.get("edges") or graph.get("relations") or []))
        else:
            nodes = graph.get("nodes") or graph.get("entities") or []
            edges = graph.get("edges") or graph.get("relations") or []
        dump_json(out / "entities.json", nodes)
        dump_json(out / "relations.json", edges)
        graph["_entities_export"], graph["_relations_export"] = nodes, edges
        structural_checks, critical, graph_uncertainty = verify.structural_validation(graph)
        if binding_audit:
            structural_checks.append({"check": "Source-table bindings compiled completely", "result": "fail" if binding_errors else "pass", "detail": {"panels": len(binding_audit), "errors": binding_errors}})
        critical.extend(binding_errors)
        result["binding_audit"] = binding_audit
        result["verification"].extend(structural_checks)
        result["uncertainty"].extend(graph_uncertainty)
        result["uncertainty"].extend(graph.get("uncertainty") or [])
        if critical:
            result["case_status"] = "blocked"
            result["missing_information"].extend({"field": "graph.json", "reason": item} for item in critical)
            mirror_early_result(result_path, result, contract, graph)
            return result
        all_text = json.dumps(graph, ensure_ascii=False)
        font = discover_font(all_text, graph.get("font"))
        dump_json(out / "probe.json", environment_probe(font))
        if font.get("substitution"):
            result["uncertainty"].extend(font.get("notes") or ["Font substitution was required."])
        style_path = ROOT / "templates" / "style.json"
        style = caseio.read_json(style_path)
        svg_text, metadata, change_log = render_graph(graph, font, style)
        svg_path = out / names["svg"]
        svg_path.write_text(svg_text, encoding="utf-8", newline="\n")
        result["artifact"] = {"editable_source": names["svg"], "exports": [], "preview": names["png"]}
        result["change_log"] = change_log or [{"file": names["svg"], "change": "Rendered from graph.json", "reason": "Deterministic rendering preserves one shared scientific intermediate representation."}]
        result["verification"].extend(verify.svg_validation(svg_path, graph, metadata))
        dump_json(out / "data_map.json", metadata.get("data_map") or [])
        graph["_data_map"] = metadata.get("data_map") or []
        result["export_attempts"] = []
        _write_result(result_path, result)
        dpi = int((graph.get("export") or {}).get("dpi") or style.get("export", {}).get("dpi", 200))
        exported = export.export_figure(svg_path, out / names["pdf"], out / names["png"], dpi, deadline=deadline)
        result["export_attempts"] = exported["attempts"]
        result["verification"].extend(exported["checks"])
        if exported["pdf"]:
            result["artifact"]["exports"].append(names["pdf"])
        if exported["png"]:
            result["artifact"]["exports"].append(names["png"])
        else:
            result["artifact"].pop("preview", None)
        evidence_items = evidence.verify_all_evidence(graph, manifest)
        result["evidence"] = evidence_items
        evidence_checks, evidence_ok = verify.evidence_validation(graph, evidence_items)
        result["verification"].extend(evidence_checks)
        if metadata.get("edit_errors"):
            result["verification"].append({"check": "All requested edits applied", "result": "fail", "detail": metadata["edit_errors"]})
        result["source_versions"] = manifest.get("files", [])
        result["data_map"] = metadata.get("data_map") or []
        result["layout"] = {"canvas": metadata.get("canvas"), "overlaps": metadata.get("overlaps"), "overflows": metadata.get("overflows")}
        result["chart_scales"] = metadata.get("chart_scales") or []
        result["visual_review"] = graph.get("visual_review") or []
        result["visual_observations"] = graph.get("visual_observations") or []
        dump_json(out / "visual_review.json", result["visual_review"])
        dump_json(out / "visual_observations.json", result["visual_observations"])
        result["verification"].extend(verify.visual_review_validation(graph, manifest))
        if metadata.get("source_sha256"):
            result["edit_provenance"] = {"source_svg": metadata.get("source_path"), "source_sha256": metadata.get("source_sha256"), "preserved_ids": metadata.get("preserved_ids"), "effective_styles": metadata.get("effective_styles") or [], "unexpected_diffs": metadata.get("unexpected_diffs") or [], "text_run_errors": metadata.get("text_run_errors") or []}
        contract_missing = apply_contract(result, contract, graph)
        result["missing_information"].extend(contract_missing)
        failed_checks = [v for v in result["verification"] if v.get("result") == "fail"]
        complete = (
            not critical and contract is not None and evidence_ok and exported["pdf"] and exported["png"] and not failed_checks
            and not contract_missing and result["parse"]["status"] in ("ok", "partial")
        )
        result["case_status"] = "complete" if complete else ("blocked" if contract is None else "incomplete")
        # Re-apply status aliases after the final status has been determined.
        update_status_aliases(result, contract)
        _write_result(result_path, result)
        return result
    except Exception as exc:
        result["case_status"] = "failed"
        result.setdefault("parse", {"status": "failed", "notes": []})
        result["missing_information"].append({"field": "runtime", "reason": f"{type(exc).__name__}: {exc}"})
        result["uncertainty"].append("Execution stopped before all required outputs could be validated.")
        result["error"] = {"type": type(exc).__name__, "message": str(exc)}
        try:
            mirror_early_result(result_path, result, contract, graph or {})
        except Exception:
            _write_result(result_path, result)
        print(traceback.format_exc(), file=sys.stderr)
        return result


def main():
    parser = argparse.ArgumentParser(description="Generate or edit one source-bound scientific figure.")
    parser.add_argument("--case", required=True, help="Path to one case.json")
    parser.add_argument("--out", required=True, help="Case output directory")
    parser.add_argument("--task", help="Optional explicit task.md path")
    parser.add_argument("--graph", help="Agent-curated graph.json; omit only for embedded/explicit fallback")
    parser.add_argument("--prepare", action="store_true", help="Only index actual materials and write probe/result skeleton")
    args = parser.parse_args()
    result = run(args)
    print(json.dumps({"case_id": result.get("case_id"), "case_status": result.get("case_status"), "result": str(Path(args.out).resolve() / "result.json"), "artifact": result.get("artifact")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
