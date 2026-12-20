"""Per-vehicle separation of maintenance, DTC history, and Overview text (v0.4.2 fixes)."""

import json
import os

import pytest


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("XJ_SCANNER_CONFIG_DIR", str(tmp_path))
    return tmp_path


def test_maintenance_legacy_store_migrates_to_fj(cfg):
    import maintenance as m

    (cfg / "maintenance.json").write_text(json.dumps({
        "odometer": 61234, "odometer_updated": None, "records": [], "custom_items": [],
    }), encoding="utf-8")
    assert m.load("fj")["odometer"] == 61234
    assert m.load("xj")["odometer"] is None
    assert m.load("trx")["odometer"] is None


def test_maintenance_odometer_and_records_are_per_vehicle(cfg):
    import maintenance as m

    m.set_odometer(61234, "fj")
    m.set_odometer(150000, "xj")
    m.add_record("engine_oil", "2026-01-01", 150000, "xj oil", vehicle="xj")
    assert m.load("fj")["odometer"] == 61234
    assert m.load("xj")["odometer"] == 150000
    assert m.load("trx")["odometer"] is None
    assert m.history("fj") == []
    assert len(m.history("xj")) == 1
    assert m.history("trx") == []
    # default calls stay FJ (backwards compatible)
    assert m.load()["odometer"] == 61234


def test_maintenance_schedule_per_vehicle(cfg):
    import maintenance as m

    fj_names = {it["name"] for it in m.all_items("fj")}
    assert "Inspect 4WD differentials, transfer case, fuel system" in fj_names
    for vid in ("xj", "trx"):
        names = {it["name"] for it in m.all_items(vid)}
        assert "Inspect 4WD differentials, transfer case, fuel system" not in names
        assert "ATF replacement if severe use" not in names
        assert all(it["interval_miles"] is None for it in m.all_items(vid))
        assert m.VEHICLE_NAMES[vid] in m.schedule_note(vid)


def test_dtc_history_filters_by_vehicle(cfg):
    import dtc_history as h

    h.record_codes(["P0171", "P0456"], "fj", "Health Check", status="stored")
    h.record_codes(["P0300"], "xj", "Read fault codes", status="stored")
    assert {r["code"] for r in h.search("", vehicle="fj")} == {"P0171", "P0456"}
    assert {r["code"] for r in h.search("", vehicle="xj")} == {"P0300"}
    assert h.search("", vehicle="trx") == []
    assert set(r["code"] for r in h.recent(6, vehicle="xj")) == {"P0300"}
    assert set(r["code"] for r in h.summary(vehicle="fj")) == {"P0171", "P0456"}
    assert len(h.search("")) == 3
    h.clear(vehicle="xj")
    assert len(h.search("")) == 2
    assert h.search("", vehicle="xj") == []


def test_overview_text_per_vehicle():
    import fj_plus_ui as ui

    assert ui.VEHICLE_OVERVIEWS["fj"][0].startswith("2012 Toyota FJ Cruiser")
    assert "295/75R17" in ui.VEHICLE_OVERVIEWS["fj"][1]
    for vid in ("xj", "trx"):
        title, summary = ui.VEHICLE_OVERVIEWS[vid]
        assert "FJ" not in title
        assert "295/75R17" not in summary and "3.73" not in summary


def _tk_root():
    tk = pytest.importorskip("tkinter")
    if not os.environ.get("DISPLAY"):
        pytest.skip("no DISPLAY")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    return root


def test_tuning_reset_keeps_tire_and_load_updates_box(cfg, tmp_path):
    root = _tk_root()
    try:
        from tkinter import ttk
        import tuning_ui

        panel = tuning_ui.TuningPanel(root, lambda: "fj", lambda: "DEMO",
                                      config_path=str(tmp_path / "tuning.json"))
        panel.pack()
        root.update()
        assert panel.tire_var.get() == "295/75R17"
        prof = tmp_path / "prof.json"
        panel._sync_fields_into_working()
        panel.ecu.export_profile(str(prof), panel.working_calibration)

        panel.reset_to_stock()
        root.update()
        assert panel.tire_var.get() == "295/75R17"
        assert panel.tire_entry.get() == "295/75R17"
        assert panel.working_calibration["drivetrain"]["tire_size"] == "295/75R17"
        assert "34.42" in panel.metrics_var.get()

        # Simulate the tire having been changed to stock, then load the 295 profile.
        panel.tire_var.set("265/70R17")
        panel._sync_fields_into_working()
        panel.working_calibration = panel.ecu.import_profile(str(prof))["calibration"]
        panel._load_fields_from_working()
        panel._show_tire_from_working()
        root.update()
        assert panel.tire_entry.get() == "295/75R17"
        assert "34.42" in panel.metrics_var.get()
    finally:
        root.destroy()
