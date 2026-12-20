"""Local DTC history for FJ Plus. Read-only with respect to the vehicle."""

from __future__ import annotations

import csv
import json
import uuid

from fj_plus_store import load_json, now_iso, save_json, store_path
from reference_data import format_dtc_detail, lookup_dtc

STORE_NAME = "dtc_history.json"


def _path():
    return store_path(STORE_NAME)


def load():
    data = load_json(_path(), [])
    if isinstance(data, dict) and isinstance(data.get("entries"), list):
        return list(data["entries"])
    if isinstance(data, list):
        return data
    return []


def save(entries):
    save_json(_path(), list(entries))
    return entries


def _describe(code, vehicle):
    entry = lookup_dtc(code, vehicle or "fj")
    if entry and entry.get("meaning"):
        return str(entry["meaning"])
    try:
        import dtc_table
        fn = getattr(dtc_table, "describe_dtc", None)
        if callable(fn):
            text = fn(code)
            if text:
                return str(text)
    except Exception:
        pass
    try:
        from trx_obd import describe_dtc
        text = describe_dtc(code)
        if text:
            return str(text)
    except Exception:
        pass
    return ""


def _normalize_codes(codes):
    out = []
    for item in codes or []:
        if isinstance(item, dict):
            code = str(item.get("code") or "").strip().upper()
            status = str(item.get("status") or "")
            desc = item.get("description")
        else:
            code = str(item).strip().upper()
            status = ""
            desc = None
        if code:
            out.append((code, status, desc))
    return out


def record_codes(codes, vehicle, source, status="", freeze_frame=None):
    """Append one history entry per code. Returns the new entries."""
    entries = load()
    added = []
    ts = now_iso()
    veh = vehicle or ""
    for code, item_status, desc in _normalize_codes(codes):
        st = item_status or status or ""
        description = desc if desc else _describe(code, veh)
        rec = {
            "id": uuid.uuid4().hex[:12],
            "timestamp": ts,
            "vehicle": veh,
            "source": source or "",
            "code": code,
            "status": st,
            "description": description or "",
        }
        if freeze_frame is not None:
            rec["freeze_frame"] = freeze_frame
        entries.append(rec)
        added.append(rec)
    save(entries)
    return added


def entry_vehicle(rec):
    """Vehicle id an entry belongs to. Entries saved before vehicle tagging count as FJ."""
    return str((rec or {}).get("vehicle") or "").strip().lower() or "fj"


def _matches_vehicle(rec, vehicle):
    if not vehicle:
        return True
    return entry_vehicle(rec) == str(vehicle).strip().lower()


def search(query, vehicle=None, status=None):
    needle = (query or "").strip().lower()
    status_f = (status or "").strip().lower()
    if status_f in ("all", "*", "any"):
        status_f = ""
    out = []
    for rec in load():
        if not _matches_vehicle(rec, vehicle):
            continue
        if status_f and str(rec.get("status") or "").lower() != status_f:
            continue
        if needle:
            blob = " ".join([
                str(rec.get("code") or ""),
                str(rec.get("description") or ""),
                str(rec.get("source") or ""),
                str(rec.get("status") or ""),
                str(rec.get("timestamp") or ""),
                str(rec.get("vehicle") or ""),
            ]).lower()
            if needle not in blob:
                continue
        out.append(rec)
    out.sort(key=lambda r: str(r.get("timestamp") or ""), reverse=True)
    return out


def summary(vehicle=None):
    """Per-code count, first seen, last seen (optionally for one vehicle)."""
    by_code = {}
    for rec in load():
        if not _matches_vehicle(rec, vehicle):
            continue
        code = rec.get("code") or ""
        if not code:
            continue
        ts = rec.get("timestamp") or ""
        slot = by_code.get(code)
        if slot is None:
            by_code[code] = {
                "code": code,
                "count": 1,
                "first_seen": ts,
                "last_seen": ts,
                "description": rec.get("description") or "",
            }
        else:
            slot["count"] += 1
            if ts and (not slot["first_seen"] or ts < slot["first_seen"]):
                slot["first_seen"] = ts
            if ts and (not slot["last_seen"] or ts > slot["last_seen"]):
                slot["last_seen"] = ts
            if rec.get("description"):
                slot["description"] = rec["description"]
    rows = list(by_code.values())
    rows.sort(key=lambda r: r["code"])
    return rows


def detail(code, vehicle="fj"):
    """Reference lookup text for a code (meaning, causes, checks, source)."""
    return format_dtc_detail(code, vehicle or "fj", indent="")


def get_entry(entry_id):
    for rec in load():
        if rec.get("id") == entry_id:
            return rec
    return None


def delete_entry(entry_id):
    entries = load()
    kept = [e for e in entries if e.get("id") != entry_id]
    save(kept)
    return len(kept) != len(entries)


def recent(limit=8, vehicle=None):
    rows = [r for r in load() if _matches_vehicle(r, vehicle)]
    rows.sort(key=lambda r: str(r.get("timestamp") or ""), reverse=True)
    return rows[:limit]


_EXPORT_FIELDS = [
    "id", "timestamp", "vehicle", "source", "code", "status", "description", "freeze_frame",
]


def export_csv(path, vehicle=None):
    rows = search("", vehicle=vehicle)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=_EXPORT_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for rec in rows:
            row = {k: rec.get(k, "") for k in _EXPORT_FIELDS}
            ff = rec.get("freeze_frame")
            if isinstance(ff, (dict, list)):
                row["freeze_frame"] = json.dumps(ff, ensure_ascii=False)
            writer.writerow(row)
    return path


def export_json(path, vehicle=None):
    rows = search("", vehicle=vehicle)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(rows, fh, indent=2, default=str)
        fh.write("\n")
    return path


def clear(vehicle=None):
    """Clear all history, or only one vehicle's entries when vehicle is given."""
    if vehicle:
        save([r for r in load() if not _matches_vehicle(r, vehicle)])
    else:
        save([])
    return True
