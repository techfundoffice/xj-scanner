"""FJ Cruiser maintenance tracker (local JSON, no vehicle writes).

Schedule items are seeded from the Reference maintenance_schedule section of
pc/reference/fj.json. Intervals and notes come from that source; this module
does not invent torque or fluid-spec numbers.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from fj_plus_store import load_json, now_iso, save_json, store_path
from reference_data import load_vehicle_reference

STORE_NAME = "maintenance.json"
DUE_SOON_MILES = 500
DUE_SOON_FRACTION = 0.10

_DEFAULT_STORE = {
    "odometer": None,
    "odometer_updated": None,
    "records": [],
    "custom_items": [],
}


def _ref_item(label_substr, items):
    needle = label_substr.lower()
    for it in items:
        if needle in str(it.get("label", "")).lower():
            return it
    return {}


def _notes_from(it, extra=""):
    parts = []
    if it.get("value"):
        parts.append(str(it["value"]))
    if it.get("notes"):
        parts.append(str(it["notes"]))
    if extra:
        parts.append(extra)
    return " ".join(parts).strip()


def build_fj_schedule():
    """Build the FJ schedule from reference/fj.json maintenance_schedule."""
    ref = load_vehicle_reference("fj") or {}
    section = (ref.get("sections") or {}).get("maintenance_schedule") or {}
    src_items = list(section.get("items") or [])

    s5 = _ref_item("5,000", src_items)
    s10 = _ref_item("10,000", src_items)
    s15 = _ref_item("15,000", src_items)
    s30 = _ref_item("30,000", src_items)
    s60 = _ref_item("60,000", src_items)
    s100 = _ref_item("100,000", src_items)
    s120 = _ref_item("120,000", src_items)

    def item(item_id, name, miles, months, src, extra="", inspect_only=False,
             repeat_miles=None, repeat_months=None):
        rec = {
            "id": item_id,
            "name": name,
            "interval_miles": miles,
            "interval_months": months,
            "inspect_only": inspect_only,
            "source_label": src.get("label", ""),
            "source_text": src.get("value", ""),
            "notes": _notes_from(src, extra),
            "source": src.get("source", ""),
        }
        if repeat_miles is not None:
            rec["interval_miles_repeat"] = repeat_miles
        if repeat_months is not None:
            rec["interval_months_repeat"] = repeat_months
        return rec

    schedule = [
        item("tire_rotation", "Tire rotation / minor inspection", 5000, 6, s5),
        item("minor_inspection", "Minor inspection (fluids, brakes, wipers)", 5000, 6, s5,
             inspect_only=True),
        item("engine_oil", "Engine oil & oil filter", 10000, 12, s10,
             extra="Severe service (dirt/dust, towing, short cold trips, heavy idling): "
                   "oil & filter every 5,000 miles, as noted on the 5,000-mile schedule line."),
        item("prop_shaft", "Propeller shaft lubrication", 15000, 18, s15),
        item("chassis_inspect", "Inspect ball joints, boots, steering, brakes", 15000, 18, s15,
             inspect_only=True),
        item("engine_air_filter", "Engine air filter", 30000, 36, s30),
        item("cabin_air_filter", "Cabin air filter", 30000, 36, s30),
        item("drivetrain_inspect", "Inspect 4WD differentials, transfer case, fuel system",
             30000, 36, s30, inspect_only=True),
        item("drive_belt", "Drive belt inspection", 60000, 72, s60,
             extra="First inspection at 60,000 miles; every 15,000 miles thereafter.",
             inspect_only=True, repeat_miles=15000, repeat_months=18),
        item("atf_severe", "ATF replacement if severe use", 60000, 72, s60,
             extra="Replace ATF WS if severe use (towing/heavy load)."),
        item("coolant", "Engine coolant first replacement", 100000, 120, s100),
        item("spark_plugs", "Spark plugs", 120000, 144, s120),
    ]
    return schedule


FJ_SCHEDULE = build_fj_schedule()


def _path():
    return store_path(STORE_NAME)


VEHICLE_IDS = ("fj", "xj", "trx")
VEHICLE_NAMES = {
    "fj": "2012 Toyota FJ Cruiser",
    "xj": "1994 Cherokee XJ",
    "trx": "2023 Ram 1500 TRX",
}


def normalize_vehicle(vehicle):
    vid = str(vehicle or "fj").strip().lower()
    return vid if vid in VEHICLE_IDS else "fj"


def _clean_blob(data):
    if not isinstance(data, dict):
        data = dict(_DEFAULT_STORE)
    data = dict(data)
    data.setdefault("odometer", None)
    data.setdefault("odometer_updated", None)
    data.setdefault("records", [])
    data.setdefault("custom_items", [])
    if not isinstance(data["records"], list):
        data["records"] = []
    if not isinstance(data["custom_items"], list):
        data["custom_items"] = []
    return data


def _read_all():
    """Return the per-vehicle store. A legacy flat store (pre per-vehicle) is the FJ's."""
    raw = load_json(_path(), {})
    vehicles = {}
    if isinstance(raw, dict) and isinstance(raw.get("vehicles"), dict):
        for vid, blob in raw["vehicles"].items():
            vehicles[normalize_vehicle(vid)] = _clean_blob(blob)
    elif isinstance(raw, dict) and any(k in raw for k in _DEFAULT_STORE):
        vehicles["fj"] = _clean_blob(raw)
    return vehicles


def load(vehicle="fj"):
    """Return one vehicle's maintenance store dict, tolerating missing/corrupt files."""
    return _clean_blob(_read_all().get(normalize_vehicle(vehicle)))


def save(data, vehicle="fj"):
    vehicles = _read_all()
    vehicles[normalize_vehicle(vehicle)] = _clean_blob(data)
    save_json(_path(), {"version": 2, "vehicles": vehicles})
    return data


def set_odometer(miles, vehicle="fj"):
    data = load(vehicle)
    data["odometer"] = int(miles)
    data["odometer_updated"] = now_iso()
    save(data, vehicle)
    return data


def add_record(item_id, date, odometer, notes, cost=None, vehicle="fj"):
    data = load(vehicle)
    rec = {
        "id": uuid.uuid4().hex[:12],
        "item_id": str(item_id),
        "date": str(date),
        "odometer": int(odometer) if odometer is not None and str(odometer) != "" else None,
        "notes": notes or "",
    }
    if cost is not None and str(cost) != "":
        rec["cost"] = float(cost)
    data["records"].append(rec)
    if rec["odometer"] is not None:
        current = data.get("odometer")
        if current is None or rec["odometer"] > int(current):
            data["odometer"] = rec["odometer"]
            data["odometer_updated"] = now_iso()
    save(data, vehicle)
    return rec


def delete_record(record_id, vehicle="fj"):
    data = load(vehicle)
    before = len(data["records"])
    data["records"] = [r for r in data["records"] if r.get("id") != record_id]
    save(data, vehicle)
    return before != len(data["records"])


def history(vehicle="fj"):
    recs = list(load(vehicle).get("records") or [])
    recs.sort(key=lambda r: (str(r.get("date") or ""), r.get("odometer") or 0), reverse=True)
    return recs


def generic_schedule(vehicle):
    """Owner checklist for vehicles without a bundled factory schedule.

    No intervals are invented: items carry no mileage/month interval, so the
    owner's manual governs when each service is due.
    """
    name = VEHICLE_NAMES.get(normalize_vehicle(vehicle), str(vehicle))
    note = (f"Generic checklist for the {name}; no factory interval is bundled. "
            "Follow the owner's manual for intervals.")
    rows = [
        ("engine_oil", "Engine oil & oil filter", False),
        ("minor_inspection", "Inspection (fluids, brakes, belts, hoses)", True),
        ("tire_rotation", "Tire rotation", False),
        ("engine_air_filter", "Engine air filter", False),
        ("coolant", "Engine coolant", False),
        ("spark_plugs", "Spark plugs", False),
        ("transmission_fluid", "Transmission fluid / filter", False),
        ("drivetrain_fluid", "Differential / transfer case fluid", False),
    ]
    return [{
        "id": item_id, "name": label, "interval_miles": None, "interval_months": None,
        "inspect_only": inspect, "source_label": "", "source_text": "", "notes": note,
        "source": "",
    } for item_id, label, inspect in rows]


def schedule_for(vehicle="fj"):
    if normalize_vehicle(vehicle) == "fj":
        return [dict(it) for it in FJ_SCHEDULE]
    return generic_schedule(vehicle)


def schedule_note(vehicle="fj"):
    vid = normalize_vehicle(vehicle)
    if vid == "fj":
        return "Schedule from the FJ Cruiser reference maintenance schedule."
    return (f"Generic checklist for the {VEHICLE_NAMES[vid]} "
            "(no factory schedule bundled; see the owner's manual for intervals).")


def all_items(vehicle="fj"):
    items = schedule_for(vehicle)
    for custom in load(vehicle).get("custom_items") or []:
        if isinstance(custom, dict) and custom.get("id"):
            items.append(dict(custom))
    return items


def _parse_date(value):
    if not value:
        return None
    text = str(value).strip()[:10]
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
        except ValueError:
            return None


def _months_between(start, end):
    months = (end.year - start.year) * 12 + (end.month - start.month)
    if end.day < start.day:
        months -= 1
    return months


def _latest_record(records, item_id):
    matched = [r for r in records if r.get("item_id") == item_id]
    if not matched:
        return None

    def sort_key(r):
        d = _parse_date(r.get("date")) or date.min
        odo = r.get("odometer")
        odo_n = int(odo) if odo is not None else -1
        return (d, odo_n)

    return max(matched, key=sort_key)


def _interval_for(item, last):
    miles = item.get("interval_miles")
    months = item.get("interval_months")
    if last is not None:
        if item.get("interval_miles_repeat") is not None:
            miles = item["interval_miles_repeat"]
        if item.get("interval_months_repeat") is not None:
            months = item["interval_months_repeat"]
    return miles, months


def _due_soon_window(interval_miles):
    if not interval_miles:
        return DUE_SOON_MILES
    return max(DUE_SOON_MILES, DUE_SOON_FRACTION * float(interval_miles))


def item_status(item, records, odometer, today=None):
    """Compute last service, next due, miles remaining, and status for one item."""
    today = today or date.today()
    last = _latest_record(records, item["id"])
    interval_miles, interval_months = _interval_for(item, last)
    last_odo = last.get("odometer") if last else None
    last_date = last.get("date") if last else None

    if last_odo is not None and interval_miles is not None:
        next_due_mi = int(last_odo) + int(interval_miles)
    elif interval_miles is not None:
        next_due_mi = int(interval_miles)
    else:
        next_due_mi = None

    miles_left = None
    if next_due_mi is not None and odometer is not None:
        miles_left = int(next_due_mi) - int(odometer)

    months_since = None
    months_left = None
    parsed = _parse_date(last_date) if last_date else None
    if parsed is not None:
        months_since = _months_between(parsed, today)
        if interval_months is not None:
            months_left = int(interval_months) - months_since

    overdue_miles = miles_left is not None and miles_left <= 0
    overdue_time = months_left is not None and months_left < 0
    due_soon_miles = (
        miles_left is not None
        and miles_left > 0
        and miles_left <= _due_soon_window(interval_miles)
    )

    if overdue_miles or overdue_time:
        status = "OVERDUE"
    elif due_soon_miles:
        status = "DUE SOON"
    elif last is None:
        status = "NO RECORD"
    else:
        status = "OK"

    return {
        "id": item["id"],
        "name": item.get("name", item["id"]),
        "interval_miles": interval_miles,
        "interval_months": interval_months,
        "inspect_only": bool(item.get("inspect_only")),
        "notes": item.get("notes", ""),
        "source": item.get("source", ""),
        "source_text": item.get("source_text", ""),
        "source_label": item.get("source_label", ""),
        "last_odometer": last_odo,
        "last_date": last_date,
        "last_record_id": last.get("id") if last else None,
        "next_due_mi": next_due_mi,
        "miles_left": miles_left,
        "months_since": months_since,
        "months_left": months_left,
        "status": status,
    }


def items_with_status(odometer=None, vehicle="fj"):
    data = load(vehicle)
    if odometer is None:
        odometer = data.get("odometer")
    records = data.get("records") or []
    return [item_status(it, records, odometer) for it in all_items(vehicle)]


def due_counts(odometer=None, vehicle="fj"):
    rows = items_with_status(odometer, vehicle)
    overdue = sum(1 for r in rows if r["status"] == "OVERDUE")
    due_soon = sum(1 for r in rows if r["status"] == "DUE SOON")
    return {"overdue": overdue, "due_soon": due_soon, "total": len(rows)}
