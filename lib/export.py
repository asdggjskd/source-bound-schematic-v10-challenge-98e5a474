"""Real SVG-to-PDF/PNG export with recorded dependency fallbacks."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import struct
import subprocess
import time
import re
import xml.etree.ElementTree as ET


def _run(command, timeout=180):
    proc = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if proc.returncode:
        raise RuntimeError(f"{Path(command[0]).name} exited {proc.returncode}: {proc.stderr.decode('utf-8', errors='replace')[:600]}")
    return proc.stdout


def _check(name, ok, detail="", warn=False):
    return {"check": name, "result": "pass" if ok else ("warn" if warn else "fail"), "detail": str(detail)}


def _svg_size(path: Path):
    try:
        root = ET.parse(path).getroot()
        view_box = [float(v) for v in re.split(r"[\s,]+", root.get("viewBox", "").strip()) if v]
        if len(view_box) == 4:
            return view_box[2], view_box[3]
        return float(re.match(r"[0-9.]+", root.get("width", "")).group()), float(re.match(r"[0-9.]+", root.get("height", "")).group())
    except Exception:
        return None


def _stamp_png_dpi(path: Path, dpi):
    try:
        from PIL import Image
        with Image.open(path) as image:
            image.load()
            image.save(path, dpi=(dpi, dpi))
    except Exception:
        pass


def _inspect_pdf(path: Path, timeout=60):
    checks = []
    valid = path.is_file() and path.stat().st_size > 500 and path.read_bytes()[:5] == b"%PDF-"
    checks.append(_check("PDF opens at container level", valid, f"{path.name}, {path.stat().st_size if path.exists() else 0} bytes"))
    if not valid:
        return checks
    try:
        import fitz
        with fitz.open(str(path)) as document:
            checks.append(_check("PDF page parse", len(document) > 0, f"pages={len(document)}"))
            embedded = []
            for page in document:
                for font in page.get_fonts(full=True):
                    xref, basefont = font[0], font[3]
                    try:
                        extracted = document.extract_font(xref)
                        embedded.append({"font": basefont, "embedded": bool(extracted and extracted[-1])})
                    except Exception:
                        embedded.append({"font": basefont, "embedded": None})
            if embedded:
                checks.append(_check("PDF fonts embedded", all(f["embedded"] for f in embedded), json.dumps(embedded, ensure_ascii=False)))
    except ImportError:
        pdffonts = shutil.which("pdffonts")
        if pdffonts:
            try:
                text = _run([pdffonts, str(path)], timeout=timeout).decode("utf-8", errors="replace")
                lines = [line for line in text.splitlines()[2:] if line.strip()]
                checks.append(_check("PDF fonts embedded", bool(lines) and all(" yes " in f" {line} " for line in lines), "\n".join(lines[:20])))
            except Exception as exc:
                checks.append(_check("PDF fonts embedded", False, str(exc), warn=True))
        else:
            checks.append({"check": "PDF fonts embedded", "result": "not_checked", "detail": "Neither pymupdf nor pdffonts is available."})
    except Exception as exc:
        checks.append(_check("PDF page parse", False, f"{type(exc).__name__}: {exc}"))
    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        try:
            text = _run([pdftotext, str(path), "-"], timeout=timeout).decode("utf-8", errors="replace").strip()
            checks.append(_check("PDF text remains selectable", bool(text), f"extracted_characters={len(text)}"))
        except Exception as exc:
            checks.append(_check("PDF text remains selectable", False, str(exc), warn=True))
    return checks


def _inspect_png(path: Path, dpi, expected=None):
    checks = []
    valid = path.is_file() and path.stat().st_size > 1024 and path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    checks.append(_check("PNG exists and exceeds 1 KB", valid, f"{path.name}, {path.stat().st_size if path.exists() else 0} bytes"))
    if not valid:
        return checks
    try:
        from PIL import Image, ImageChops
        with Image.open(path) as image:
            image.load()
            width, height = image.size
            rgb = image.convert("RGB")
            difference = ImageChops.difference(rgb, Image.new("RGB", rgb.size, "white"))
            nonblank = difference.getbbox() is not None
            checks.append(_check("PNG preview is non-blank", nonblank, f"size={width}x{height}, mode={image.mode}"))
            checks.append(_check("PNG color space is inspectable", image.mode in ("RGB", "RGBA", "L", "LA", "P"), f"mode={image.mode}"))
            dpi_value = image.info.get("dpi")
            matches = expected is None or (abs(width - expected[0]) <= 2 and abs(height - expected[1]) <= 2)
            checks.append(_check("PNG raster matches requested DPI scale", matches, f"requested_dpi={dpi}; raster={width}x{height}; expected={expected}; metadata_dpi={dpi_value}"))
    except ImportError:
        data = path.read_bytes()
        width, height = struct.unpack(">II", data[16:24])
        checks.append({"check": "PNG preview is non-blank", "result": "not_checked", "detail": f"Pillow unavailable; PNG size={width}x{height}"})
    except Exception as exc:
        checks.append(_check("PNG raster validation", False, f"{type(exc).__name__}: {exc}"))
    return checks


def export_figure(svg_path: Path, pdf_path: Path, png_path: Path, dpi=200, deadline=None):
    checks, attempts = [], []
    pdf_done, png_done = False, False
    def expired():
        return deadline is not None and time.monotonic() >= deadline
    def remaining():
        return max(0.1, min(180, deadline - time.monotonic())) if deadline is not None else 180
    svg_size = _svg_size(svg_path)
    expected_png = (round(svg_size[0] * dpi / 96), round(svg_size[1] * dpi / 96)) if svg_size else None
    if expired():
        return {"pdf": False, "png": False, "checks": [_check("PDF export", False, "Internal time budget exhausted before export."), _check("PNG export", False, "Internal time budget exhausted before export.")], "attempts": [{"renderer": "all", "result": "skipped_budget"}]}
    try:
        import cairosvg
        try:
            cairosvg.svg2pdf(url=str(svg_path), write_to=str(pdf_path))
            pdf_done = pdf_path.exists()
            attempts.append({"renderer": "cairosvg", "target": "pdf", "result": "pass" if pdf_done else "fail"})
        except Exception as exc:
            attempts.append({"renderer": "cairosvg", "target": "pdf", "result": "fail", "detail": str(exc)})
        try:
            if expired():
                raise TimeoutError("Internal export budget exhausted before PNG rendering.")
            cairosvg.svg2png(url=str(svg_path), write_to=str(png_path), dpi=dpi, scale=dpi / 96)
            png_done = png_path.exists()
            attempts.append({"renderer": "cairosvg", "target": "png", "result": "pass" if png_done else "fail", "dpi": dpi})
        except Exception as exc:
            attempts.append({"renderer": "cairosvg", "target": "png", "result": "fail", "detail": str(exc)})
    except (ImportError, OSError) as exc:
        attempts.append({"renderer": "cairosvg", "result": "unavailable", "detail": str(exc)})
    if not pdf_done and not expired():
        rsvg = shutil.which("rsvg-convert")
        if rsvg:
            try:
                _run([rsvg, "-f", "pdf", "-o", str(pdf_path), str(svg_path)], timeout=remaining())
                pdf_done = pdf_path.exists()
                attempts.append({"renderer": "rsvg-convert", "target": "pdf", "result": "pass"})
            except Exception as exc:
                attempts.append({"renderer": "rsvg-convert", "target": "pdf", "result": "fail", "detail": str(exc)})
    if not pdf_done and not expired():
        office = shutil.which("libreoffice") or shutil.which("soffice")
        if office:
            try:
                _run([office, "--headless", "--convert-to", "pdf", "--outdir", str(pdf_path.parent), str(svg_path)], timeout=remaining())
                generated = pdf_path.parent / f"{svg_path.stem}.pdf"
                if generated != pdf_path and generated.exists():
                    generated.replace(pdf_path)
                pdf_done = pdf_path.exists()
                attempts.append({"renderer": "libreoffice", "target": "pdf", "result": "pass" if pdf_done else "fail"})
            except Exception as exc:
                attempts.append({"renderer": "libreoffice", "target": "pdf", "result": "fail", "detail": str(exc)})
    if not pdf_done and not expired():
        try:
            import fitz
            document = fitz.open(str(svg_path))
            pdf_bytes = document.convert_to_pdf()
            pdf_path.write_bytes(pdf_bytes)
            pdf_done = True
            attempts.append({"renderer": "pymupdf", "target": "pdf", "result": "pass"})
        except Exception as exc:
            attempts.append({"renderer": "pymupdf", "target": "pdf", "result": "unavailable", "detail": str(exc)})
    if not png_done and pdf_done and not expired():
        pdftoppm = shutil.which("pdftoppm")
        if pdftoppm:
            try:
                prefix = str(png_path.with_suffix(""))
                _run([pdftoppm, "-r", str(dpi), "-png", "-singlefile", str(pdf_path), prefix], timeout=remaining())
                generated = Path(prefix + ".png")
                if generated != png_path and generated.exists():
                    generated.replace(png_path)
                png_done = png_path.exists()
                attempts.append({"renderer": "pdftoppm", "target": "png", "result": "pass", "dpi": dpi})
            except Exception as exc:
                attempts.append({"renderer": "pdftoppm", "target": "png", "result": "fail", "detail": str(exc)})
    if not png_done and pdf_done and not expired():
        try:
            import fitz
            with fitz.open(str(pdf_path)) as document:
                pix = document[0].get_pixmap(matrix=fitz.Matrix(dpi / 72, dpi / 72), alpha=False)
                pix.save(str(png_path))
            png_done = True
            attempts.append({"renderer": "pymupdf", "target": "png", "result": "pass", "dpi": dpi})
        except Exception as exc:
            attempts.append({"renderer": "pymupdf", "target": "png", "result": "unavailable", "detail": str(exc)})
    if png_done:
        _stamp_png_dpi(png_path, dpi)
    checks.extend(_inspect_pdf(pdf_path, timeout=max(0.1, min(60, remaining()))) if pdf_done else [_check("PDF export", False, "No renderer produced a PDF; see export_attempts.")])
    checks.extend(_inspect_png(png_path, dpi, expected_png) if png_done else [_check("PNG export", False, "No renderer produced a PNG; see export_attempts.")])
    return {"pdf": pdf_done, "png": png_done, "checks": checks, "attempts": attempts}
