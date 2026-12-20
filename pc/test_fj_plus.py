"""Tests for FJ Plus: config store, maintenance, trips, DTC history, GUI smoke."""

from __future__ import annotations

import json
import os
import sys
from datetime import date, timedelta

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("XJ_SCANNER_CONFIG_DIR", str(tmp_path))
    return tmp_path


def test_config_dir_override(cfg):
    import fj_plus_store as store

    path = store.config_dir()
    assert path == str(cfg)
    assert os.path.isdir(path)
    store.save_json(os.path.join(path, "probe.json"), {"ok": True})
    assert store.load_json(os.path.join(path, "probe.json"), {}) == {"ok": True}
    missing = store.load_json(os.path.join(path, "nope.json"), {"d": 1})
    assert missing == {"d": 1}
    bad = os.path.join(path, "bad.json")
    with open(bad, "w", encoding="utf-8") as fh:
        fh.write("{not json")
    assert store.load_json(bad, ["fallback"]) == ["fallback"]
    stamp = store.now_iso()
    assert "T" in stamp
    assert stamp[-6] in "+-" or stamp.endswith("Z") or "+" in stamp[10:] or "-" in stamp[10:]


def test_maintenance_status_math(cfg):
    import maintenance as m

    ids = {it["id"] for it in m.FJ_SCHEDULE}
    for needed in (
        "tire_rotation", "engine_oil", "prop_shaft", "engine_air_filter",
        "cabin_air_filter", "drive_belt", "atf_severe", "coolant", "spark_plugs",
        "drivetrain_inspect", "chassis_inspect",
    ):
        assert needed in ids
    oil = next(it for it in m.FJ_SCHEDULE if it["id"] == "engine_oil")
    assert oil["interval_miles"] == 10000
    assert "5,000" in oil["notes"] or "5000" in oil["notes"] or "severe" in oil["notes"].lower()
    assert oil.get("source_text")
    belt = next(it for it in m.FJ_SCHEDULE if it["id"] == "drive_belt")
    assert belt["interval_miles"] == 60000
    assert belt.get("interval_miles_repeat") == 15000

    m.set_odometer(2000)
    rows = {r["id"]: r for r in m.items_with_status()}
    assert rows["tire_rotation"]["status"] == "NO RECORD"
    assert rows["tire_rotation"]["next_due_mi"] == 5000
    assert rows["tire_rotation"]["miles_left"] == 3000

    m.set_odometer(4600)
    rows = {r["id"]: r for r in m.items_with_status()}
    assert rows["tire_rotation"]["status"] == "DUE SOON"
    assert rows["tire_rotation"]["miles_left"] == 400

    m.set_odometer(5000)
    rows = {r["id"]: r for r in m.items_with_status()}
    assert rows["tire_rotation"]["status"] == "OVERDUE"

    rec = m.add_record("tire_rotation", date.today().isoformat(), 5000, "rotated")
    assert rec["id"]
    data = m.load()
    assert data["odometer"] == 5000
    rows = {r["id"]: r for r in m.items_with_status()}
    assert rows["tire_rotation"]["status"] == "OK"
    assert rows["tire_rotation"]["next_due_mi"] == 10000
    assert rows["tire_rotation"]["miles_left"] == 5000
    assert rows["tire_rotation"]["last_odometer"] == 5000

    m.set_odometer(9600)
    rows = {r["id"]: r for r in m.items_with_status()}
    assert rows["tire_rotation"]["status"] == "DUE SOON"

    m.set_odometer(10000)
    rows = {r["id"]: r for r in m.items_with_status()}
    assert rows["tire_rotation"]["status"] == "OVERDUE"

    old = (date.today() - timedelta(days=400)).isoformat()
    m.add_record("engine_oil", old, 1000, "oil")
    m.set_odometer(2000)
    rows = {r["id"]: r for r in m.items_with_status()}
    assert rows["engine_oil"]["status"] == "OVERDUE"
    assert rows["engine_oil"]["months_since"] >= 12

    hist = m.history()
    assert any(r["item_id"] == "tire_rotation" for r in hist)
    assert m.delete_record(rec["id"]) is True
    assert all(r["id"] != rec["id"] for r in m.history())

    m.add_record("spark_plugs", date.today().isoformat(), 12000, "higher odo")
    assert m.load()["odometer"] == 12000


def test_trip_math_synthetic_samples(cfg):
    import trip_log as t

    rec = t.TripRecorder()
    rec.start(started_at="2026-01-01T12:00:00-08:00")
    rec.add_sample({0x0D: 0, 0x0C: 700, 0x10: 4.2}, t=0.0)
    rec.add_sample({0x0D: 0, 0x0C: 700, 0x10: 4.2}, t=10.0)
    rec.add_sample({0x0D: 60, 0x0C: 2000, 0x10: 14.7}, t=10.0)
    rec.add_sample({0x0D: 60, 0x0C: 2000, 0x10: 14.7}, t=70.0)
    trip = rec.stop(ended_at="2026-01-01T12:01:10-08:00")

    # 10 s idle + 60 s at 60 mph = 1.0 mile
    assert trip["duration_s"] == pytest.approx(70.0, abs=0.01)
    assert trip["distance_mi"] == pytest.approx(1.0, abs=0.02)
    assert trip["idle_s"] == pytest.approx(10.0, abs=0.05)
    assert trip["max_speed_mph"] == pytest.approx(60.0)
    assert trip["max_rpm"] == pytest.approx(2000.0)
    assert trip["sample_count"] == 4
    assert trip["fuel_method"] == t.METHOD_MAF
    assert trip["fuel_gal"] is not None and trip["fuel_gal"] > 0
    assert trip["mpg"] is not None and trip["mpg"] > 0

    rec2 = t.TripRecorder()
    rec2.start()
    rec2.add_sample({0x0D: 30, 0x0C: 1500}, t=0.0)
    rec2.add_sample({0x0D: 30, 0x0C: 1500}, t=120.0)
    trip2 = rec2.stop()
    assert trip2["distance_mi"] == pytest.approx(1.0, abs=0.01)
    assert trip2["mpg"] is None
    assert trip2["fuel_method"] == t.METHOD_NONE

    rec3 = t.TripRecorder()
    rec3.start()
    rec3.add_sample({0x0D: 60, 0x0C: 1800, 0x5E: 3.785, 0x10: 20.0}, t=0.0)
    rec3.add_sample({0x0D: 60, 0x0C: 1800, 0x5E: 3.785, 0x10: 20.0}, t=3600.0)
    trip3 = rec3.stop()
    assert trip3["fuel_method"] == t.METHOD_FUEL_RATE
    assert trip3["distance_mi"] == pytest.approx(60.0, abs=0.05)
    assert trip3["fuel_gal"] == pytest.approx(1.0, abs=0.02)
    assert trip3["mpg"] == pytest.approx(60.0, abs=1.0)

    # Known MAF: 14.7 g/s, lambda 1 -> 1 g/s fuel. 3600 s -> 3600 g -> 3600/745 L
    rec4 = t.TripRecorder()
    rec4.start()
    rec4.add_sample({0x0D: 60, 0x0C: 1800, 0x10: 14.7, 0x24: 1.0}, t=0.0)
    rec4.add_sample({0x0D: 60, 0x0C: 1800, 0x10: 14.7, 0x24: 1.0}, t=3600.0)
    trip4 = rec4.stop()
    expected_gal = (3600.0 / 745.0) / 3.785
    assert trip4["fuel_gal"] == pytest.approx(expected_gal, rel=0.01)
    assert trip4["mpg"] == pytest.approx(60.0 / expected_gal, rel=0.02)


def test_trip_from_session_jsonl(cfg, tmp_path):
    from fj_obd import FJ_ALL_BY_ID
    from pro_obd import SessionRecorder
    import trip_log as t

    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    rec = SessionRecorder("fj", [0x0C, 0x0D, 0x10], FJ_ALL_BY_ID, out_dir=str(log_dir))
    rec.write({0x0C: 700, 0x0D: 0, 0x10: 4.0})
    rec.write({0x0C: 1800, 0x0D: 45, 0x10: 18.0})
    rec.close()

    trip = t.trip_from_session_jsonl(rec.jsonl_path)
    assert trip["sample_count"] == 2
    assert trip["max_speed_mph"] == pytest.approx(45.0)
    assert trip["fuel_method"] == t.METHOD_MAF
    assert trip["vehicle"] == "fj"
    saved = t.save_trip(trip)
    assert saved["id"]
    listed = t.list_trips()
    assert any(x["id"] == saved["id"] for x in listed)


def test_trips_export_csv_json(cfg, tmp_path):
    import trip_log as t

    trip = {
        "id": "abc123",
        "start": "2026-01-01T12:00:00-08:00",
        "end": "2026-01-01T12:10:00-08:00",
        "duration_s": 600,
        "distance_mi": 5.5,
        "avg_speed_mph": 33.0,
        "idle_s": 20,
        "fuel_gal": 0.25,
        "mpg": 22.0,
        "fuel_method": t.METHOD_MAF,
        "max_speed_mph": 55,
        "max_rpm": 2400,
        "sample_count": 40,
    }
    t.save_trip(trip)
    csv_path = tmp_path / "trips_export.csv"
    json_path = tmp_path / "trips_export.json"
    t.export_csv(str(csv_path))
    t.export_json(str(json_path))
    text = csv_path.read_text(encoding="utf-8")
    assert "distance_mi" in text
    assert "5.5" in text
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert isinstance(data, list) and data[0]["id"] == "abc123"
    assert t.delete_trip("abc123") is True
    assert t.list_trips() == []


def test_dtc_history_record_search_summary_lookup(cfg, tmp_path):
    import dtc_history as h

    added = h.record_codes(["P0171", "P0456"], "fj", "Read fault codes", status="stored")
    assert len(added) == 2
    assert added[0]["code"] == "P0171"
    assert "Lean" in added[0]["description"] or "lean" in added[0]["description"].lower() or added[0]["description"]

    h.record_codes(
        [{"code": "P0171", "description": "System Too Lean (Bank 1)"}],
        "fj", "Health Check", status="pending",
        freeze_frame={"dtc": "P0171", "readings": [{"name": "Engine RPM", "value": 1950, "unit": "rpm"}]},
    )
    found = h.search("p0171")
    assert len(found) >= 2
    pending = h.search("", status="pending")
    assert all(r["status"] == "pending" for r in pending)
    by_source = h.search("health check")
    assert by_source

    summ = {row["code"]: row for row in h.summary()}
    assert summ["P0171"]["count"] == 2
    assert summ["P0456"]["count"] == 1
    assert summ["P0171"]["first_seen"]
    assert summ["P0171"]["last_seen"]

    detail = h.detail("P0171", "fj")
    assert "Meaning" in detail or "Lean" in detail or "lean" in detail.lower()

    csv_path = tmp_path / "dtc_export.csv"
    json_path = tmp_path / "dtc_export.json"
    h.export_csv(str(csv_path))
    h.export_json(str(json_path))
    assert "P0171" in csv_path.read_text(encoding="utf-8")
    exported = json.loads(json_path.read_text(encoding="utf-8"))
    assert any(r["code"] == "P0456" for r in exported)

    entry_id = added[0]["id"]
    assert h.delete_entry(entry_id) is True
    h.clear()
    assert h.search("") == []
    assert h.summary() == []


@pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="no DISPLAY")
def test_gui_smoke_new_tabs(cfg):
    import tkinter as tk
    from tkinter import ttk
    import xj_scan

    try:
        probe = tk.Tk()
        probe.destroy()
    except Exception as e:
        pytest.skip(f"Tk cannot open a window: {e}")

    labels = []
    real_mainloop = tk.Misc.mainloop

    def fake_mainloop(self, *a, **k):
        def walk(w):
            for c in w.winfo_children():
                if isinstance(c, ttk.Notebook):
                    for tab_id in c.tabs():
                        labels.append(c.tab(tab_id, "text"))
                walk(c)
        walk(self)
        self.destroy()

    tk.Misc.mainloop = fake_mainloop
    try:
        xj_scan.run_gui("fj")
    finally:
        tk.Misc.mainloop = real_mainloop

    for needed in ("Overview", "Maintenance", "Trips", "DTC History"):
        assert needed in labels, f"missing tab {needed!r} in {labels}"
    for existing in (
        "Live Data", "Health Check", "I/M Readiness", "Freeze Frame",
        "Mode 06 Tests", "Reference", "Ask",
    ):
        assert existing in labels, f"existing tab {existing!r} missing from {labels}"
    assert labels[0] == "Overview"
