"""Input, source indexing, and output-contract handling.

No scientific interpretation is performed here.  The index preserves page,
paragraph, table row/column, raw cell text, and file hashes for later checks.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET
import zipfile

TEXT_SUFFIXES = {".md", ".txt", ".html", ".htm", ".xml"}
TABLE_SUFFIXES = {".csv", ".tsv", ".json", ".xlsx"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"}
SOURCE_SUFFIXES = TEXT_SUFFIXES | TABLE_SUFFIXES | IMAGE_SUFFIXES | {".pdf", ".svg"}
CONTRACT_KEYS = ("output_contract", "contract", "contracts", "spec")
PATH_KEYS = ("path", "file", "file_path", "source_path", "input_path")


def read_json(path: Path):
    with path.open("r", encoding="utf-8-sig") as handle:
        return json.load(handle)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def norm_text(value) -> str:
    import unicodedata
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(value or ""))).strip()


def case_identifier(case: dict, case_path: Path) -> str:
    for key in ("case_id", "id", "input_id"):
        value = case.get(key)
        if value not in (None, ""):
            return str(value)
    return case_path.parent.name or case_path.stem


def find_contract(case: dict):
    for key in CONTRACT_KEYS:
        value = case.get(key)
        if value is None:
            continue
        if key != "output_contract" and isinstance(value, dict) and "output_contract" in value:
            return value["output_contract"]
        return value
    return None


def _field(name, spec=None, required=True):
    if isinstance(spec, str):
        spec = {"description": spec}
    elif spec is None:
        spec = {}
    elif not isinstance(spec, dict):
        spec = {"description": str(spec)}
    item = dict(spec)
    item["key"] = str(name)
    item["required"] = bool(spec.get("required", required))
    return item


def contract_fields(contract):
    """Return field descriptors without assuming a particular contract dialect."""
    if isinstance(contract, list):
        fields = []
        for item in contract:
            if isinstance(item, str):
                fields.append(_field(item))
            elif isinstance(item, dict):
                name = item.get("key") or item.get("name") or item.get("field")
                if name:
                    fields.append(_field(name, item))
        return fields
    if not isinstance(contract, dict):
        return []
    if isinstance(contract.get("fields"), (list, dict)):
        return contract_fields(contract["fields"])
    if isinstance(contract.get("properties"), dict):
        required = set(contract.get("required") or [])
        return [_field(k, v, k in required) for k, v in contract["properties"].items()]
    metadata = {"title", "description", "version", "type", "required", "$schema"}
    return [_field(k, v) for k, v in contract.items() if k not in metadata]


def requested_filenames(contract, graph=None):
    names = {"svg": "figure.svg", "pdf": "figure.pdf", "png": "figure.png"}
    for ext in names:
        candidate = (graph or {}).get("filenames", {}).get(ext)
        if candidate:
            names[ext] = Path(str(candidate)).name
    for field in contract_fields(contract):
        key = field["key"].lower()
        candidate = field.get("const") or field.get("filename") or field.get("path")
        if not isinstance(candidate, str):
            continue
        suffix = Path(candidate).suffix.lower().lstrip(".")
        if suffix in names and (suffix in key or field.get("const") or field.get("filename")):
            names[suffix] = Path(candidate).name
    return names


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            pass
    return data.decode("utf-8", errors="replace")


def _pdf_pages(path: Path, timeout=180):
    errors = []
    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        try:
            proc = subprocess.run(
                [pdftotext, "-layout", str(path), "-"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
            )
            if proc.returncode == 0:
                text = _decode(proc.stdout)
                pages = text.split("\f")
                if pages and not pages[-1].strip():
                    pages.pop()
                return pages, errors
            errors.append(f"pdftotext: {_decode(proc.stderr)[:400]}")
        except Exception as exc:
            errors.append(f"pdftotext: {type(exc).__name__}: {exc}")
    try:
        import fitz
        with fitz.open(str(path)) as document:
            return [page.get_text("text") for page in document], errors
    except Exception as exc:
        errors.append(f"pymupdf: {type(exc).__name__}: {exc}")
    return [], errors


def _pdf_page_choices(case, pages, limit=12):
    if not pages:
        return []
    if len(pages) <= 8:
        return list(range(1, len(pages) + 1))
    case_text = json.dumps(case, ensure_ascii=False)
    targets = set(re.findall(r"(?i)(?:fig(?:ure)?\.?|图)\s*0*(\d{1,3})", case_text))
    def score_page(text):
        best = 3
        for target in targets:
            if re.search(r"(?i)(?:fig(?:ure)?\.?|图)\s*0*" + re.escape(target) + r"(?!\d)", text):
                best = 0 if re.search(r"(?i)(?:fig(?:ure)?\.?|图)\s*0*" + re.escape(target) + r"\s*[:.]", text) else 1
                break
        if best == 3 and re.search(r"(?i)(?:fig(?:ure)?\.?|图)\s*\d{1,3}\s*[:.]", text):
            best = 2
        return best
    ranked = sorted(((score_page(text), index + 1) for index, text in enumerate(pages)), key=lambda item: (item[0], item[1]))
    selected = set()
    for score, page in ranked:
        if score == 3 and selected:
            continue
        for candidate in ((page - 1, page, page + 1) if score <= 1 else (page,)):
            if 1 <= candidate <= len(pages) and len(selected) < limit:
                selected.add(candidate)
        if len(selected) >= limit:
            break
    if not selected:
        selected.update(range(1, min(limit, len(pages)) + 1))
    return sorted(selected)


def _render_pdf_page_previews(path: Path, page_numbers, work_dir, deadline=None):
    if not page_numbers or work_dir is None:
        return [], []
    output_dir = Path(work_dir) / "source-pages"
    output_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = re.sub(r"[^A-Za-z0-9_.-]+", "-", path.stem).strip("-") or "source"
    prefix_name = f"{safe_stem}-{sha256_file(path)[:10]}"
    pdftoppm = shutil.which("pdftoppm")
    rendered, errors = [], []
    document = None
    for page in page_numbers:
        if deadline is not None and time.monotonic() >= deadline:
            errors.append("PDF page preview rendering stopped at the internal time budget.")
            break
        prefix = output_dir / f"{prefix_name}-page-{page}"
        target = Path(str(prefix) + ".png")
        try:
            if not target.is_file() or target.stat().st_size < 1024:
                if pdftoppm:
                    remaining = max(1, min(90, deadline - time.monotonic())) if deadline is not None else 90
                    proc = subprocess.run([pdftoppm, "-f", str(page), "-l", str(page), "-singlefile", "-r", "160", "-png", str(path), str(prefix)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=remaining)
                    if proc.returncode:
                        raise RuntimeError(_decode(proc.stderr)[:400])
                else:
                    if document is None:
                        import fitz
                        document = fitz.open(str(path))
                    pix = document[page - 1].get_pixmap(matrix=fitz.Matrix(160 / 72, 160 / 72), alpha=False)
                    pix.save(str(target))
            if target.is_file():
                rendered.append({"page": page, "path": str(target.resolve()), "dpi": 160, "sha256": sha256_file(target)})
        except Exception as exc:
            errors.append(f"page {page}: {type(exc).__name__}: {exc}")
    if document is not None:
        document.close()
    return rendered, errors


def _table_from_rows(source: str, rows, header=True, sheet=None, row_numbers=None):
    rows = list(rows)
    row_numbers = list(row_numbers) if row_numbers is not None else None
    if not rows:
        return None
    width = max(len(row) for row in rows)
    padded = [list(row) + [""] * (width - len(row)) for row in rows]
    if header:
        columns = [str(v).strip() or f"column_{i + 1}" for i, v in enumerate(padded[0])]
        data = padded[1:]
        offset = 2
    else:
        columns = [f"column_{i + 1}" for i in range(width)]
        data = padded
        offset = 1
    # Preserve physical addressing even when a wide table repeats a header.
    # Existing exact-header evidence remains valid; duplicate names receive a
    # deterministic suffix and every physical cell also has column_N alias.
    fields, seen, used = [], {}, set()
    raw_names = set(columns)
    for index, name in enumerate(columns, 1):
        seen[name] = seen.get(name, 0) + 1
        candidate = name
        if seen[name] > 1 or candidate in used:
            suffix = seen[name]
            candidate = f"{name}__{suffix}"
            while candidate in raw_names or candidate in used:
                suffix += 1
                candidate = f"{name}__{suffix}"
        fields.append(candidate)
        used.add(candidate)
    records = []
    for index, values in enumerate(data):
        cell_values = {fields[i]: values[i] for i in range(width)}
        for i in range(width):
            cell_values.setdefault(f"column_{i + 1}", values[i])
        records.append({
            "row": row_numbers[index + (1 if header else 0)] if row_numbers is not None else index + offset,
            "values": cell_values,
            "raw": values,
            "cells": [{"column": i + 1, "field": fields[i], "header": columns[i], "value": values[i]} for i in range(width)],
        })
    header_record = None
    if header:
        values = padded[0]
        cell_values = {fields[i]: values[i] for i in range(width)}
        for i in range(width):
            cell_values.setdefault(f"column_{i + 1}", values[i])
        header_record = {"row": row_numbers[0] if row_numbers is not None else 1, "values": cell_values, "raw": values, "cells": [{"column": i + 1, "field": fields[i], "header": columns[i], "value": values[i]} for i in range(width)]}
    return {"source": source, "sheet": sheet, "columns": columns, "fields": fields, "header": header_record, "rows": records}


def _read_delimited(path: Path):
    text = _decode(path.read_bytes())
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;")
    except csv.Error:
        dialect = csv.excel_tab if path.suffix.lower() == ".tsv" else csv.excel
    rows = list(csv.reader(text.splitlines(), dialect))
    return _table_from_rows(path.name, rows, header=True)


def _xlsx_tables(path: Path):
    """Small read-only XLSX reader; values remain raw strings."""
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path) as archive:
        shared = []
        if "xl/sharedStrings.xml" in archive.namelist():
            root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            for item in root.findall("m:si", ns):
                shared.append("".join(t.text or "" for t in item.iter() if t.tag.endswith("}t")))
        sheet_labels = {}
        if "xl/workbook.xml" in archive.namelist() and "xl/_rels/workbook.xml.rels" in archive.namelist():
            rel_root = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
            relationships = {rel.get("Id"): rel.get("Target") for rel in rel_root.iter()}
            book_root = ET.fromstring(archive.read("xl/workbook.xml"))
            for sheet in book_root.iter():
                if not sheet.tag.endswith("}sheet"):
                    continue
                target = relationships.get(sheet.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"), "")
                if target.startswith("/"):
                    archive_name = target.lstrip("/")
                elif target.startswith("xl/"):
                    archive_name = target
                else:
                    archive_name = "xl/" + target
                if archive_name:
                    sheet_labels[archive_name] = sheet.get("name")
        sheet_names = sorted(
            (n for n in archive.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)),
            key=lambda n: int(re.search(r"(\d+)", Path(n).stem).group(1)),
        )
        tables = []
        for sheet_index, sheet_name in enumerate(sheet_names, 1):
            root = ET.fromstring(archive.read(sheet_name))
            rows, row_numbers = [], []
            for row_index, row in enumerate(root.findall(".//m:sheetData/m:row", ns), 1):
                values = []
                row_numbers.append(int(row.get("r", row_index)))
                for cell in row.findall("m:c", ns):
                    ref = cell.get("r", "")
                    match = re.match(r"([A-Z]+)", ref)
                    col = 0
                    if match:
                        for char in match.group(1):
                            col = col * 26 + ord(char) - 64
                        col -= 1
                    while len(values) <= col:
                        values.append("")
                    value_node = cell.find("m:v", ns)
                    inline = cell.find("m:is", ns)
                    raw = value_node.text if value_node is not None and value_node.text is not None else ""
                    if cell.get("t") == "s" and raw:
                        try:
                            raw = shared[int(raw)]
                        except (ValueError, IndexError):
                            pass
                    elif cell.get("t") == "inlineStr" and inline is not None:
                        raw = "".join(t.text or "" for t in inline.iter() if t.tag.endswith("}t"))
                    values[col] = raw
                rows.append(values)
            table = _table_from_rows(path.name, rows, header=True, sheet=sheet_labels.get(sheet_name, f"sheet{sheet_index}"), row_numbers=row_numbers)
            if table:
                tables.append(table)
        return tables


def _json_tables(path: Path):
    value = read_json(path)
    candidates = value if isinstance(value, list) else value.get("rows") if isinstance(value, dict) else None
    if not isinstance(candidates, list) or not candidates or not all(isinstance(r, dict) for r in candidates):
        return []
    columns = []
    for row in candidates:
        for key in row:
            if key not in columns:
                columns.append(key)
    raw_rows = [["" if row.get(c) is None else str(row.get(c)) for c in columns] for row in candidates]
    return _table_from_rows(path.name, [columns] + raw_rows, header=True)


def _resolve_path(value: str, case_dir: Path):
    expanded = Path(os.path.expandvars(os.path.expanduser(value)))
    candidates = [expanded] if expanded.is_absolute() else [case_dir / expanded, Path("/input") / expanded]
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved.is_file():
            return resolved
    return None


def _collect_references(value, case_dir: Path, found: set, inline: list, missing: list, label="case"):
    if isinstance(value, dict):
        path_value = next((value.get(k) for k in PATH_KEYS if isinstance(value.get(k), str)), None)
        if path_value:
            path = _resolve_path(path_value, case_dir)
            if path:
                found.add(path)
            else:
                missing.append({"source": path_value, "error": "Referenced input file not found."})
        for key in ("text", "content"):
            if isinstance(value.get(key), str) and value[key].strip() and not path_value:
                inline.append({"source": str(value.get("name") or label), "text": value[key]})
                break
        for child in value.values():
            if isinstance(child, (dict, list)):
                _collect_references(child, case_dir, found, inline, missing, label)
    elif isinstance(value, list):
        for child in value:
            _collect_references(child, case_dir, found, inline, missing, label)
    elif isinstance(value, str):
        if len(value) < 1024 and "\n" not in value and Path(value).suffix.lower() in SOURCE_SUFFIXES:
            path = _resolve_path(value, case_dir)
            if path:
                found.add(path)
            else:
                missing.append({"source": value, "error": "Referenced input file not found."})
        elif value.strip() and len(value) > 40:
            inline.append({"source": label, "text": value})


def prepare_materials(case: dict, case_path: Path, task_path: Path | None = None, deadline=None, work_dir=None):
    case_dir = case_path.parent
    files, inline, missing_references = set(), [], []
    for key in ("materials", "inputs", "files", "resources", "artifacts", "sources", "task", "prompt", "instruction"):
        if key in case:
            _collect_references(case[key], case_dir, files, inline, missing_references, key)
    if task_path is None:
        candidate = case_dir / "task.md"
        task_path = candidate if candidate.exists() else Path("/input/task.md")
    if task_path and task_path.is_file():
        files.add(task_path.resolve())
    # Runtime cases commonly place material beside case.json without listing every file.
    try:
        for candidate in case_dir.rglob("*"):
            if candidate.is_file() and candidate.suffix.lower() in SOURCE_SUFFIXES and candidate.name != case_path.name:
                if not any(part.startswith(".") for part in candidate.relative_to(case_dir).parts):
                    files.add(candidate.resolve())
    except OSError:
        pass
    manifest = {
        "case_id": case_identifier(case, case_path),
        "case_path": str(case_path),
        "task_path": str(task_path) if task_path else None,
        "output_contract": find_contract(case),
        "files": [], "segments": [], "tables": [], "images": [], "editable_sources": [],
        "inline_sources": [], "errors": list(missing_references), "notes": [],
    }
    for item in inline:
        source = item["source"]
        manifest["inline_sources"].append({"source": source, "sha256": hashlib.sha256(item["text"].encode()).hexdigest()})
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n|(?<=\.)\s+(?=[A-Z])", item["text"]) if p.strip()]
        for index, paragraph in enumerate(paragraphs, 1):
            manifest["segments"].append({"source": source, "paragraph": index, "text": paragraph})
    for path in sorted(files, key=lambda p: str(p)):
        if deadline is not None and time.monotonic() >= deadline:
            manifest["errors"].append({"source": path.name, "error": "Material indexing stopped at the internal time budget; remaining files require inspection."})
            break
        record = {"name": path.name, "path": str(path), "suffix": path.suffix.lower()}
        try:
            record["bytes"] = path.stat().st_size
            record["sha256"] = sha256_file(path)
            manifest["files"].append(record)
            suffix = path.suffix.lower()
            if suffix == ".pdf":
                remaining = max(1, min(180, deadline - time.monotonic())) if deadline is not None else 180
                pages, errors = _pdf_pages(path, timeout=remaining)
                manifest["errors"].extend({"source": path.name, "error": e} for e in errors)
                if not pages or not any(p.strip() for p in pages):
                    manifest["errors"].append({"source": path.name, "error": "No extractable text; inspect rendered pages/OCR before making claims."})
                for page, text in enumerate(pages, 1):
                    if text.strip():
                        manifest["segments"].append({"source": path.name, "source_path": str(path), "page": page, "text": text})
                record["pdf_pages"] = [{"page": page, "text_characters": len(text.strip())} for page, text in enumerate(pages, 1)]
                record["visual_review_required"] = True
                choices = _pdf_page_choices(case, pages)
                previews, preview_errors = _render_pdf_page_previews(path, choices, work_dir, deadline=deadline)
                record["rendered_pages"] = previews
                manifest["errors"].extend({"source": path.name, "error": f"PDF page preview: {error}"} for error in preview_errors)
            elif suffix in TEXT_SUFFIXES or suffix == ".svg":
                text = _decode(path.read_bytes())
                if suffix == ".svg":
                    manifest["editable_sources"].append(record.copy())
                paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
                for index, paragraph in enumerate(paragraphs, 1):
                    manifest["segments"].append({"source": path.name, "source_path": str(path), "paragraph": index, "text": paragraph})
            elif suffix in TABLE_SUFFIXES:
                text = _decode(path.read_bytes()) if suffix != ".xlsx" else ""
                if text.strip():
                    manifest["segments"].append({"source": path.name, "source_path": str(path), "paragraph": 1, "text": text})
                if suffix == ".xlsx":
                    tables = _xlsx_tables(path)
                elif suffix == ".json":
                    tables = _json_tables(path)
                else:
                    table = _read_delimited(path)
                    tables = [table] if table else []
                for table in tables:
                    table["source_path"] = str(path)
                manifest["tables"].extend(tables)
            elif suffix in IMAGE_SUFFIXES:
                record["visual_review_required"] = True
                manifest["images"].append(record.copy())
        except Exception as exc:
            manifest["errors"].append({"source": path.name, "path": str(path), "error": f"{type(exc).__name__}: {exc}"})
    if not manifest["segments"] and not manifest["tables"] and not manifest["images"] and not manifest["editable_sources"]:
        manifest["errors"].append({"source": "case", "error": "No usable source material was located."})
    if manifest["images"]:
        manifest["notes"].append("Image inputs are registered but not interpreted automatically; inspect the actual image before using it.")
    if any(f.get("suffix") == ".pdf" for f in manifest["files"]):
        manifest["notes"].append("PDF text extraction does not capture graphical arrow semantics; render and inspect the relevant full source pages and panels before encoding visual relationships.")
    return manifest
