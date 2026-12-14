"""Conservative fallback for explicitly stated relations; no external knowledge."""
from __future__ import annotations

import re

KIND_WORDS = {
    "activates": "activate", "activate": "activate", "promotes": "activate",
    "inhibits": "inhibit", "inhibit": "inhibit", "suppresses": "inhibit",
    "binds": "bind", "bind": "bind", "phosphorylates": "modify",
    "transports": "transport", "contains": "contain", "precedes": "sequence",
}


def extract_graph(case, manifest):
    for key in ("graph", "graph_json", "intermediate_representation"):
        if isinstance(case.get(key), dict):
            return case[key]
    nodes, edges, lookup = [], [], {}
    patterns = [
        (re.compile(r"\b([A-Za-z][A-Za-z0-9_+()./-]{0,45}(?:\s+[A-Za-z][A-Za-z0-9_+()./-]{0,45}){0,4}?)\s+(activates|inhibits|binds(?:\s+to)?|phosphorylates|transports|contains|precedes)\s+([A-Za-z][A-Za-z0-9_+()./-]{0,45}(?:\s+[A-Za-z][A-Za-z0-9_+()./-]{0,45}){0,4}?)(?=[,.;]|$)", re.I)),
    ]
    for segment in manifest.get("segments", []):
        text = segment.get("text", "")
        for sentence in re.split(r"(?<=[.!?。！？])\s+|\n", text):
            if len(sentence) > 800:
                continue
            for pattern in patterns:
                for match in pattern.finditer(sentence):
                    src_label = match.group(1).strip()
                    dst_label = match.group(3).strip()
                    verb = match.group(2).casefold().replace(" to", "")
                    kind = KIND_WORDS.get(verb)
                    if not kind or len(src_label) > 160 or len(dst_label) > 160:
                        continue
                    evidence = {"source": segment.get("source"), "quote": sentence.strip()}
                    if "page" in segment:
                        evidence["page"] = segment["page"]
                    if "paragraph" in segment:
                        evidence["paragraph"] = segment["paragraph"]
                    ids = []
                    for label in (src_label, dst_label):
                        key = label.casefold()
                        if key not in lookup:
                            nid = f"n{len(nodes) + 1}"
                            lookup[key] = nid
                            nodes.append({"id": nid, "label": label, "type": "default", "evidence": evidence})
                        ids.append(lookup[key])
                    if ids[0] == ids[1]:
                        continue
                    edges.append({"id": f"e{len(edges) + 1}", "src": ids[0], "dst": ids[1], "kind": kind, "direction": "bidirectional" if kind == "bind" else "forward", "evidence": evidence})
                    if len(edges) >= 40:
                        break
    if not nodes:
        return {}
    return {"kind": "schematic", "title": "Explicit source-stated relationships", "nodes": nodes, "edges": edges, "language": "en", "uncertainty": ["Fallback extraction only includes literal relation phrases; Agent review is required before scientific use."]}
