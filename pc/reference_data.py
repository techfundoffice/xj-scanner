"""Mechanic reference data loader and formatter for xj-scanner.

Loads per-vehicle JSON reference files from pc/reference/<vehicle>.json and the
shared generic SAE J2012 P0xxx DTC library from pc/reference/sae_dtcs.json.
Currently only the 2012 Toyota FJ Cruiser ('fj') has reference data; other
vehicles return None / "No reference data for this vehicle".
"""

import json
import os

REFERENCE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "reference")
NO_REFERENCE_MSG = "No reference data for this vehicle"

_CACHE = {}


def _load_json(filename):
    path = os.path.join(REFERENCE_DIR, filename)
    if path not in _CACHE:
        if not os.path.isfile(path):
            return None
        with open(path, "r", encoding="utf-8") as fh:
            _CACHE[path] = json.load(fh)
    return _CACHE[path]


def load_sae_dtcs():
    """Return the shared generic SAE P0xxx DTC dictionary (code -> entry)."""
    data = _load_json("sae_dtcs.json") or {}
    return data.get("codes", {})


def load_vehicle_reference(vehicle_id):
    """Return the reference dict for vehicle_id (e.g. 'fj'), or None if unavailable."""
    if not vehicle_id:
        return None
    vid = str(vehicle_id).strip().lower()
    if not vid.isalnum():
        return None
    return _load_json(f"{vid}.json")


def list_sections(vehicle_id):
    """Return list of (section_key, section_title) for a vehicle, or [] if none."""
    ref = load_vehicle_reference(vehicle_id)
    if not ref:
        return []
    out = [(k, v.get("title", k)) for k, v in ref.get("sections", {}).items()]
    if ref.get("service_portals"):
        out.append(("service_portals", "Official Service Info Portals"))
    return out


def lookup_dtc(code, vehicle_id="fj"):
    """Look up a DTC (e.g. 'P0171') returning meaning, likely_causes, checks, source.

    Checks vehicle-specific DTCs first (if the vehicle has reference data), then
    falls back to the shared generic SAE P0xxx library. Returns None if not found.
    """
    norm = str(code).strip().upper()
    ref = load_vehicle_reference(vehicle_id)
    if ref:
        for item in ref.get("sections", {}).get("dtcs", {}).get("items", []):
            if str(item.get("code", "")).strip().upper() == norm:
                return dict(item)
    sae = load_sae_dtcs()
    if norm in sae:
        entry = dict(sae[norm])
        entry["code"] = norm
        return entry
    return None


def format_dtc_detail(code, vehicle_id="fj", indent="    "):
    """Format a DTC reference entry (meaning, causes, checks, source) for display."""
    entry = lookup_dtc(code, vehicle_id)
    if not entry:
        return ""
    lines = [f"{indent}Meaning: {entry.get('meaning', '')}"]
    causes = entry.get("likely_causes") or []
    if causes:
        lines.append(f"{indent}Likely causes:")
        for c in causes:
            lines.append(f"{indent}  - {c}")
    checks = entry.get("checks") or []
    if checks:
        lines.append(f"{indent}Checks:")
        for ch in checks:
            lines.append(f"{indent}  - {ch}")
    src = entry.get("source")
    if src:
        lines.append(f"{indent}Source: {src}")
    return "\n".join(lines)


def _format_section(key, ref):
    lines = []
    if key == "service_portals":
        lines.append("=== Official Service Info Portals ===")
        for p in ref.get("service_portals", []):
            lines.append(f"- {p['label']}")
            lines.append(f"  URL: {p['url']}")
        if ref.get("attributions"):
            lines.append("")
            lines.append("Data Attributions:")
            for a in ref["attributions"]:
                lines.append(f"- {a['name']} ({a['license']}): {a['usage']}")
                lines.append(f"  Source: {a['source']}")
        return "\n".join(lines)

    sec = ref.get("sections", {}).get(key)
    if not sec:
        return ""
    lines.append(f"=== {sec.get('title', key)} ===")
    for item in sec.get("items", []):
        if "code" in item:
            lines.append(f"[{item['code']}] {item.get('meaning', '')}")
            if item.get("likely_causes"):
                lines.append("  Likely causes:")
                for c in item["likely_causes"]:
                    lines.append(f"    - {c}")
            if item.get("checks"):
                lines.append("  Checks:")
                for ch in item["checks"]:
                    lines.append(f"    - {ch}")
            lines.append(f"  Source: {item['source']}")
            lines.append("")
        elif "campaign" in item:
            lines.append(f"[{item['campaign']}] ({item.get('date', '')}) {item.get('component', '')}")
            lines.append(f"  Summary: {item.get('summary', '')}")
            if item.get("consequence"):
                lines.append(f"  Consequence: {item['consequence']}")
            if item.get("remedy"):
                lines.append(f"  Remedy: {item['remedy']}")
            lines.append(f"  Source: {item['source']}")
            lines.append("")
        else:
            lines.append(f"{item['label']}: {item['value']}")
            if item.get("notes"):
                lines.append(f"  Notes: {item['notes']}")
            lines.append(f"  Source: {item['source']}")
            lines.append("")
    return "\n".join(lines).rstrip()


def format_reference_text(vehicle_id, section=None):
    """Return formatted mechanic reference text for CLI or GUI display."""
    ref = load_vehicle_reference(vehicle_id)
    if not ref:
        return NO_REFERENCE_MSG

    valid_keys = [k for k, _ in list_sections(vehicle_id)]
    if section and section != "all":
        sec_norm = section.strip().lower()
        if sec_norm not in valid_keys:
            return (
                f"Unknown reference section {section!r}.\n"
                f"Available sections for {ref['vehicle']}: {', '.join(valid_keys)}"
            )
        return f"{ref['vehicle']}\n\n{_format_section(sec_norm, ref)}"

    header = [ref["vehicle"], "=" * len(ref["vehicle"]), ""]
    blocks = [_format_section(k, ref) for k in valid_keys]
    return "\n".join(header) + "\n\n".join(blocks)
