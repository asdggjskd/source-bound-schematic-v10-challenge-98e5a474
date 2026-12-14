"""Runtime font discovery and measured text wrapping."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess


def _font_candidates():
    candidates = []
    fc_list = shutil.which("fc-list")
    if fc_list:
        for query in (["fc-list", ":lang=zh"], ["fc-list"]):
            try:
                proc = subprocess.run(
                    [fc_list, "-f", "%{family}\t%{file}\n"] + query[1:],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20,
                )
                for line in proc.stdout.decode("utf-8", errors="replace").splitlines():
                    if "\t" in line:
                        family, path = line.rsplit("\t", 1)
                        if path and Path(path).is_file():
                            candidates.append((family.split(",")[0], path))
                if candidates and ":lang=zh" in query:
                    break
            except Exception:
                pass
    windows = [
        ("Microsoft YaHei", r"C:\Windows\Fonts\msyh.ttc"),
        ("SimHei", r"C:\Windows\Fonts\simhei.ttf"),
        ("Arial", r"C:\Windows\Fonts\arial.ttf"),
        ("DejaVu Sans", r"C:\Windows\Fonts\DejaVuSans.ttf"),
    ]
    linux = [
        ("Noto Sans CJK SC", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        ("Noto Sans CJK SC", "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf"),
        ("WenQuanYi Zen Hei", "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
        ("DejaVu Sans", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        ("Liberation Sans", "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"),
    ]
    candidates.extend(windows if os.name == "nt" else linux)
    seen, unique = set(), []
    for family, path in candidates:
        key = str(Path(path)).casefold()
        if key not in seen and Path(path).is_file():
            seen.add(key)
            unique.append((family, str(Path(path))))
    return unique


def discover_font(text="", preferred=None):
    candidates = _font_candidates()
    selected = None
    substitution = False
    if preferred:
        for family, path in candidates:
            if preferred.casefold() in family.casefold() or preferred.casefold() in Path(path).name.casefold():
                selected = (family, path)
                break
        substitution = selected is None
    needs_cjk = bool(re.search(r"[\u3400-\u9fff]", text or ""))
    if selected is None and needs_cjk:
        cjk_names = ("Noto", "CJK", "WenQuanYi", "YaHei", "SimHei", "Source Han")
        selected = next(((f, p) for f, p in candidates if any(n.casefold() in f.casefold() for n in cjk_names)), None)
    if selected is None:
        selected = next(((f, p) for f, p in candidates if "DejaVu Sans" in f), None)
    if selected is None and candidates:
        selected = candidates[0]
    if selected is None:
        return {"family": "sans-serif", "path": None, "substitution": True, "available": [], "notes": ["No measurable font found; using approximate text metrics."]}
    notes = []
    if substitution:
        notes.append(f"Requested font '{preferred}' was unavailable; substituted {selected[0]}.")
    return {"family": selected[0], "path": selected[1], "substitution": substitution, "available": [f for f, _ in candidates[:30]], "notes": notes}


class FontMetrics:
    def __init__(self, font):
        self.font = font
        self._pil = None
        if font.get("path"):
            try:
                from PIL import ImageFont
                self._pil = ImageFont.truetype(font["path"], 20)
            except Exception:
                self._pil = None

    def width(self, text, size=16):
        text = str(text or "")
        if self._pil is not None:
            try:
                from PIL import ImageFont
                font = ImageFont.truetype(self.font["path"], max(1, int(round(size))))
                return float(font.getlength(text))
            except Exception:
                pass
        return sum(size * (1.0 if "\u3400" <= char <= "\u9fff" else 0.56) for char in text)

    def wrap(self, text, size, max_width):
        lines = []
        for paragraph in str(text or "").splitlines() or [""]:
            tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9_.+%/=<>-]*\s*|\s+|.", paragraph)
            current = ""
            for token in tokens:
                candidate = current + token
                if current and self.width(candidate.rstrip(), size) > max_width:
                    lines.append(current.rstrip())
                    current = token.lstrip()
                    if self.width(current, size) > max_width:
                        fragment = ""
                        for char in current:
                            if fragment and self.width(fragment + char, size) > max_width:
                                lines.append(fragment)
                                fragment = char
                            else:
                                fragment += char
                        current = fragment
                else:
                    current = candidate
            if current or not lines:
                lines.append(current.rstrip())
        return lines or [""]
