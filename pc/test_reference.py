"""Tests for mechanic reference data files, source URLs, DTC lookup, and CLI --reference."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PC_DIR = os.path.dirname(os.path.abspath(__file__))
if PC_DIR not in sys.path:
    sys.path.insert(0, PC_DIR)

import reference_data as rd
import virtual_tuning as vt


EXPECTED_MAP_KEYS = (
    "shift_upshift",
    "shift_downshift",
    "tcc_lockup",
    "line_pressure",
    "throttle_torque",
    "fuel_afr",
    "ignition_timing",
    "vvt_cam_timing",
    "idle_control",
    "cold_start_enrichment",
    "knock_correction",
    "vsc_atrac",
)

THROTTLE_X = [0, 15, 30, 50, 70, 85, 100]
RPM_X = [800, 1500, 2200, 3000, 4000, 5000, 5600]
COOLANT_X = [-10, 20, 50, 85, 120, 160, 195]
SPEED_X = [5, 15, 25, 40, 55, 70, 85]

EXPECTED_MAP_META = {
    "shift_upshift": {
        "category": "Transmission",
        "x_label": "Throttle %",
        "x_values": THROTTLE_X,
        "label": "Upshift Schedule (mph vs Throttle %)",
        "unit": "mph",
        "min": 5.0,
        "max": 120.0,
        "rows": {
            "1-2": [12.0, 14.0, 18.0, 24.0, 32.0, 38.0, 42.0],
            "2-3": [22.0, 26.0, 32.0, 40.0, 50.0, 58.0, 64.0],
            "3-4": [35.0, 40.0, 48.0, 58.0, 70.0, 80.0, 88.0],
            "4-5": [48.0, 54.0, 62.0, 74.0, 88.0, 98.0, 108.0],
        },
    },
    "shift_downshift": {
        "category": "Transmission",
        "x_label": "Throttle %",
        "x_values": THROTTLE_X,
        "label": "Downshift Schedule (mph vs Throttle %)",
        "unit": "mph",
        "min": 3.0,
        "max": 115.0,
        "rows": {
            "2-1": [8.0, 9.0, 11.0, 15.0, 20.0, 24.0, 28.0],
            "3-2": [16.0, 18.0, 22.0, 28.0, 36.0, 42.0, 48.0],
            "4-3": [26.0, 30.0, 36.0, 44.0, 54.0, 62.0, 70.0],
            "5-4": [38.0, 42.0, 48.0, 58.0, 70.0, 80.0, 88.0],
        },
    },
    "tcc_lockup": {
        "category": "Transmission",
        "x_label": "Throttle %",
        "x_values": THROTTLE_X,
        "label": "TCC Lock-Up Schedule (mph vs Throttle %)",
        "unit": "mph",
        "min": 15.0,
        "max": 115.0,
        "rows": {
            "3rd Apply": [28.0, 32.0, 38.0, 46.0, 54.0, 60.0, 66.0],
            "3rd Release": [24.0, 27.0, 32.0, 38.0, 46.0, 52.0, 58.0],
            "4th Apply": [38.0, 42.0, 50.0, 58.0, 68.0, 76.0, 82.0],
            "4th Release": [32.0, 36.0, 42.0, 50.0, 58.0, 66.0, 72.0],
            "5th Apply": [48.0, 52.0, 60.0, 70.0, 80.0, 88.0, 96.0],
            "5th Release": [42.0, 46.0, 52.0, 60.0, 70.0, 78.0, 86.0],
        },
    },
    "line_pressure": {
        "category": "Transmission",
        "x_label": "Throttle %",
        "x_values": THROTTLE_X,
        "label": "Shift Firmness / Line Pressure Offset (% vs Throttle %)",
        "unit": "%",
        "min": -20.0,
        "max": 35.0,
        "rows": {
            "1-2": [-8.0, -4.0, 0.0, 6.0, 12.0, 18.0, 24.0],
            "2-3": [-6.0, -2.0, 2.0, 8.0, 14.0, 20.0, 26.0],
            "3-4": [-4.0, 0.0, 4.0, 10.0, 16.0, 22.0, 28.0],
            "4-5": [-2.0, 2.0, 6.0, 12.0, 18.0, 24.0, 30.0],
        },
    },
    "throttle_torque": {
        "category": "Engine & Chassis",
        "x_label": "Pedal %",
        "x_values": THROTTLE_X,
        "label": "Throttle / Torque Response (% Requested Torque vs Pedal %)",
        "unit": "%",
        "min": 0.0,
        "max": 100.0,
        "rows": {
            "Low RPM (<2000)": [0.0, 12.0, 26.0, 48.0, 70.0, 86.0, 100.0],
            "Mid RPM (2000-3500)": [0.0, 15.0, 32.0, 54.0, 75.0, 90.0, 100.0],
            "High RPM (>3500)": [0.0, 16.0, 34.0, 58.0, 78.0, 92.0, 100.0],
        },
    },
    "fuel_afr": {
        "category": "Engine & Chassis",
        "x_label": "RPM",
        "x_values": RPM_X,
        "label": "Fuel / AFR Target (Lambda vs RPM)",
        "unit": "lambda",
        "min": 0.72,
        "max": 1.15,
        "rows": {
            "Cruise (25% Load)": [1.00, 1.00, 1.00, 1.00, 0.99, 0.98, 0.97],
            "Part Load (50%)": [1.00, 0.99, 0.98, 0.96, 0.94, 0.92, 0.90],
            "High Load (80%)": [0.96, 0.93, 0.90, 0.88, 0.86, 0.84, 0.83],
            "WOT (100% Load)": [0.92, 0.89, 0.86, 0.84, 0.82, 0.80, 0.79],
        },
    },
    "ignition_timing": {
        "category": "Engine & Chassis",
        "x_label": "RPM",
        "x_values": RPM_X,
        "label": "Ignition / Spark Timing (°BTDC vs RPM)",
        "unit": "deg",
        "min": -10.0,
        "max": 48.0,
        "rows": {
            "Low Load (25%)": [14.0, 22.0, 28.0, 32.0, 34.0, 35.0, 35.0],
            "Mid Load (50%)": [12.0, 18.0, 23.0, 27.0, 29.0, 30.0, 30.0],
            "High Load (80%)": [10.0, 14.0, 18.0, 21.0, 23.0, 24.0, 25.0],
            "WOT (100% Load)": [8.0, 11.0, 15.0, 18.0, 20.0, 22.0, 23.0],
        },
    },
    "vvt_cam_timing": {
        "category": "Engine & Chassis",
        "x_label": "RPM",
        "x_values": RPM_X,
        "label": "Dual VVT-i Cam Timing (° vs RPM)",
        "unit": "deg",
        "min": -10.0,
        "max": 50.0,
        "rows": {
            "Intake Cam Advance (Part Load)": [0.0, 12.0, 24.0, 30.0, 28.0, 20.0, 12.0],
            "Intake Cam Advance (WOT)": [0.0, 15.0, 28.0, 34.0, 32.0, 24.0, 16.0],
            "Exhaust Cam Retard (Part Load)": [0.0, 8.0, 16.0, 20.0, 18.0, 12.0, 6.0],
            "Exhaust Cam Retard (WOT)": [0.0, 10.0, 18.0, 22.0, 20.0, 14.0, 8.0],
        },
    },
    "idle_control": {
        "category": "Engine & Chassis",
        "x_label": "Coolant Temp (°F)",
        "x_values": COOLANT_X,
        "label": "Idle Control Target (RPM vs Coolant Temp °F)",
        "unit": "RPM",
        "min": 500.0,
        "max": 2200.0,
        "rows": {
            "Park / Neutral Target": [1650.0, 1450.0, 1250.0, 1050.0, 850.0, 720.0, 680.0],
            "In-Gear (Drive) Target": [1400.0, 1250.0, 1050.0, 900.0, 750.0, 650.0, 600.0],
            "A/C On Target": [1650.0, 1500.0, 1300.0, 1100.0, 900.0, 780.0, 750.0],
        },
    },
    "cold_start_enrichment": {
        "category": "Engine & Chassis",
        "x_label": "Coolant Temp (°F)",
        "x_values": COOLANT_X,
        "label": "Cold-Start Fuel Enrichment (% vs Coolant Temp °F)",
        "unit": "%",
        "min": 0.0,
        "max": 120.0,
        "rows": {
            "Cranking Enrichment": [85.0, 62.0, 40.0, 22.0, 10.0, 3.0, 0.0],
            "Post-Start Enrichment": [48.0, 35.0, 22.0, 12.0, 5.0, 1.0, 0.0],
        },
    },
    "knock_correction": {
        "category": "Engine & Chassis",
        "x_label": "RPM",
        "x_values": RPM_X,
        "label": "Knock Correction / Retard Limits (° vs RPM)",
        "unit": "deg",
        "min": 0.0,
        "max": 18.0,
        "rows": {
            "Max Knock Retard": [6.0, 8.0, 10.0, 12.0, 12.0, 10.0, 10.0],
            "Fine Learning Limit": [3.0, 4.0, 5.0, 6.0, 6.0, 5.0, 5.0],
        },
    },
    "vsc_atrac": {
        "category": "Engine & Chassis",
        "x_label": "Speed (mph)",
        "x_values": SPEED_X,
        "label": "Traction / Stability (VSC & A-TRAC Slip Threshold % vs Speed mph)",
        "unit": "% slip",
        "min": 1.0,
        "max": 40.0,
        "rows": {
            "VSC Intervention Slip": [12.0, 10.0, 8.0, 6.0, 5.0, 4.5, 4.0],
            "A-TRAC Brake Lock Slip": [6.0, 7.0, 8.0, 10.0, 12.0, 15.0, 18.0],
            "TRAC Throttle Cut Slip": [10.0, 9.0, 7.5, 6.0, 5.0, 4.5, 4.0],
        },
    },
}


def _assert_valid_url(testcase, url, context):
    testcase.assertIsInstance(url, str, f"Missing/non-string source URL in {context}")
    testcase.assertTrue(
        url.startswith("http://") or url.startswith("https://"),
        f"Source URL must start with http(s):// in {context}: {url!r}",
    )


class TestReferenceFiles(unittest.TestCase):
    def test_all_reference_json_files_have_sources_on_every_value(self):
        ref_dir = rd.REFERENCE_DIR
        self.assertTrue(os.path.isdir(ref_dir), f"Missing reference directory: {ref_dir}")
        json_files = sorted(f for f in os.listdir(ref_dir) if f.endswith(".json"))
        self.assertIn("fj.json", json_files)
        self.assertIn("sae_dtcs.json", json_files)
        # Scope check: only FJ Cruiser vehicle file + shared SAE DTCs file
        self.assertNotIn("xj.json", json_files)
        self.assertNotIn("trx.json", json_files)

        for fname in json_files:
            path = os.path.join(ref_dir, fname)
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)

            if fname == "fj_pdfs.json":
                # PDF catalogue (Manuals & PDFs), not a reference-sections file; checked in test_manuals.py
                for key in ("owners_manuals", "recall_documents", "tsbs"):
                    self.assertGreater(len(data.get(key, [])), 0, f"{fname}:{key} empty")
                    for d in data[key]:
                        _assert_valid_url(self, d.get("url"), f"{fname}:{key}:{d.get('id')}")
            elif fname == "fj_tuning_maps.json":
                # Simulation-only virtual tuning maps, not a sourced mechanic-reference file.
                self.assertIs(data.get("simulation_only"), True, f"{fname}: simulation_only must be True")
                disclaimer = str(data.get("disclaimer") or "")
                self.assertTrue(disclaimer, f"{fname}: missing disclaimer")
                lowered = disclaimer.lower()
                self.assertIn("simulation", lowered, f"{fname}: disclaimer must mention simulation")
                self.assertTrue(
                    "not toyota factory data" in lowered or "not toyota" in lowered,
                    f"{fname}: disclaimer must state this is not Toyota factory data",
                )
                maps = data.get("maps")
                limiters = data.get("limiters")
                self.assertIsInstance(maps, dict, f"{fname}: maps missing")
                self.assertEqual(list(maps.keys()), list(EXPECTED_MAP_KEYS), f"{fname}: expected 12 maps in order")
                self.assertIsInstance(limiters, dict, f"{fname}: limiters missing")
                self.assertGreater(len(limiters), 0, f"{fname}: limiters empty")

                breakpoints = data.get("throttle_breakpoints") or []
                self.assertEqual(len(breakpoints), 7, f"{fname}: expected 7 throttle breakpoints")

                for map_key in EXPECTED_MAP_KEYS:
                    expected = EXPECTED_MAP_META[map_key]
                    block = maps.get(map_key)
                    self.assertIsInstance(block, dict, f"{fname}: {map_key} must be a dict")
                    self.assertEqual(block.get("label"), expected["label"], f"{fname}: {map_key} label")
                    self.assertEqual(block.get("category"), expected["category"], f"{fname}: {map_key} category")
                    self.assertEqual(block.get("unit"), expected["unit"], f"{fname}: {map_key} unit")
                    self.assertEqual(block.get("x_label"), expected["x_label"], f"{fname}: {map_key} x_label")
                    x_values = block.get("x_values")
                    self.assertIsInstance(x_values, list, f"{fname}: {map_key} x_values missing")
                    self.assertEqual(len(x_values), 7, f"{fname}: {map_key} needs 7 x_values")
                    self.assertEqual([float(v) for v in x_values], [float(v) for v in expected["x_values"]])
                    self.assertEqual(float(block.get("min")), expected["min"], f"{fname}: {map_key} min")
                    self.assertEqual(float(block.get("max")), expected["max"], f"{fname}: {map_key} max")
                    rows = block.get("rows")
                    self.assertIsInstance(rows, dict, f"{fname}: {map_key} rows missing")
                    self.assertEqual(list(rows.keys()), list(expected["rows"].keys()), f"{fname}: {map_key} row names")
                    for row_name, expected_vals in expected["rows"].items():
                        values = rows.get(row_name)
                        self.assertIsInstance(values, list, f"{fname}: {map_key}.{row_name} missing")
                        self.assertEqual(len(values), 7, f"{fname}: {map_key}.{row_name} needs 7 cells")
                        self.assertEqual([float(v) for v in values], expected_vals)
                        for raw in values:
                            val = float(raw)
                            self.assertGreaterEqual(val, expected["min"])
                            self.assertLessEqual(val, expected["max"])

                drivetrain = data.get("drivetrain")
                self.assertIsInstance(drivetrain, dict, f"{fname}: drivetrain missing")
                self.assertEqual(drivetrain.get("stock_tire_size"), "265/70R17")
                self.assertEqual(float(drivetrain.get("stock_tire_diameter_in")), 31.61)
                self.assertEqual(drivetrain.get("default_tire_size"), "295/75R17")
                self.assertEqual(float(drivetrain.get("default_tire_diameter_in")), 34.42)
                self.assertEqual(float(drivetrain.get("stock_final_drive")), 3.73)
                self.assertEqual(float(drivetrain.get("default_final_drive")), 3.73)
                self.assertEqual(
                    [float(v) for v in (drivetrain.get("common_final_drives") or [])],
                    [3.73, 4.10, 4.56, 4.88],
                )
                self.assertEqual(drivetrain.get("primary_calibration_id"), "")

                flash_backend = data.get("real_world_flash_backend")
                self.assertIsInstance(flash_backend, dict, f"{fname}: real_world_flash_backend missing")
                self.assertEqual(flash_backend.get("name"), "VF Tuner (OVTune) WiFlash")
                notes = str(flash_backend.get("notes") or "")
                self.assertIn("WiFlash", notes)
                self.assertIn("HP Tuners", notes)
                self.assertIn("2010", notes)
                _assert_valid_url(self, flash_backend.get("vehicle_selector_url"), f"{fname}:vehicle_selector_url")
                _assert_valid_url(self, flash_backend.get("setup_guide_url"), f"{fname}:setup_guide_url")
                _assert_valid_url(self, flash_backend.get("ecu_id_manual_url"), f"{fname}:ecu_id_manual_url")
                self.assertIs(flash_backend.get("requires_primary_cal_id_verification"), True)
            elif fname == "sae_dtcs.json":
                _assert_valid_url(self, data.get("source"), f"{fname}:top")
                codes = data.get("codes", {})
                self.assertGreater(len(codes), 20)
                for code, entry in codes.items():
                    self.assertTrue(entry.get("meaning"), f"{fname}:{code} missing meaning")
                    self.assertTrue(entry.get("likely_causes"), f"{fname}:{code} missing likely_causes")
                    self.assertTrue(entry.get("checks"), f"{fname}:{code} missing checks")
                    _assert_valid_url(self, entry.get("source"), f"{fname}:{code}")
            else:
                for idx, a in enumerate(data.get("attributions", [])):
                    _assert_valid_url(self, a.get("source"), f"{fname}:attributions[{idx}]")
                for idx, p in enumerate(data.get("service_portals", [])):
                    _assert_valid_url(self, p.get("url"), f"{fname}:service_portals[{idx}].url")
                    _assert_valid_url(self, p.get("source"), f"{fname}:service_portals[{idx}].source")
                sections = data.get("sections", {})
                self.assertGreater(len(sections), 0)
                for sec_key, sec in sections.items():
                    items = sec.get("items", [])
                    self.assertGreater(len(items), 0, f"{fname}:{sec_key} has no items")
                    for idx, item in enumerate(items):
                        _assert_valid_url(self, item.get("source"), f"{fname}:{sec_key}[{idx}]")

    def test_fj_required_sections_present(self):
        ref = rd.load_vehicle_reference("fj")
        self.assertIsNotNone(ref)
        required = {
            "engine_drivetrain",
            "fluids",
            "torque_specs",
            "spark_plugs",
            "tires_wheels",
            "maintenance_schedule",
            "firing_order",
            "fuses_relays",
            "sensor_locations",
            "dtcs",
            "recalls_tsbs",
        }
        self.assertTrue(required.issubset(set(ref["sections"].keys())))

    def test_xj_and_trx_have_no_reference_data(self):
        for vid in ("xj", "trx"):
            self.assertIsNone(rd.load_vehicle_reference(vid))
            self.assertEqual(rd.list_sections(vid), [])
            self.assertEqual(rd.format_reference_text(vid), rd.NO_REFERENCE_MSG)

    def test_dtc_lookup_and_formatting(self):
        for code in ("P0171", "P0456", "P0300", "P2714", "C1210"):
            entry = rd.lookup_dtc(code, "fj")
            self.assertIsNotNone(entry, f"Expected DTC entry for {code}")
            self.assertTrue(entry.get("meaning"))
            self.assertTrue(entry.get("likely_causes"))
            self.assertTrue(entry.get("checks"))
            _assert_valid_url(self, entry.get("source"), f"lookup_dtc({code})")
            detail = rd.format_dtc_detail(code, "fj")
            self.assertIn("Meaning:", detail)
            self.assertIn("Likely causes:", detail)
            self.assertIn("Checks:", detail)

    def test_cli_reference_outputs(self):
        script = os.path.join(PC_DIR, "xj_scan.py")

        res_fj = subprocess.run(
            [sys.executable, script, "--vehicle", "fj", "--reference"],
            capture_output=True, text=True, check=True,
        )
        self.assertIn("2012 Toyota FJ Cruiser", res_fj.stdout)
        self.assertIn("DENSO SK20HR11", res_fj.stdout)
        self.assertIn("14V475000", res_fj.stdout)
        self.assertIn("https://techinfo.toyota.com/", res_fj.stdout)

        res_fluids = subprocess.run(
            [sys.executable, script, "--vehicle", "fj", "--reference", "fluids"],
            capture_output=True, text=True, check=True,
        )
        self.assertIn("Fluids & Capacities", res_fluids.stdout)
        self.assertIn("SAE 0W-20", res_fluids.stdout)
        self.assertNotIn("Firing Order", res_fluids.stdout)

        for vid in ("xj", "trx"):
            res_other = subprocess.run(
                [sys.executable, script, "--vehicle", vid, "--reference"],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(res_other.stdout.strip(), rd.NO_REFERENCE_MSG)


class TestVirtualFjCalibration(unittest.TestCase):
    def setUp(self):
        vt._DEFINITIONS_CACHE = None
        self.ecu = vt.VirtualFJEcu()

    def test_map_keys_and_default_calibration_validate(self):
        self.assertEqual(vt.MAP_KEYS, EXPECTED_MAP_KEYS)
        cal = self.ecu.read_calibration()
        self.assertEqual(list((cal.get("maps") or {}).keys()), list(EXPECTED_MAP_KEYS))
        errors = self.ecu.validate_calibration(cal)
        self.assertEqual(errors, [], f"Default calibration failed validation: {errors}")
        stock = self.ecu.stock_calibration
        self.assertEqual(float(stock["drivetrain"]["final_drive_ratio"]), 3.73)
        self.assertEqual(float(cal["drivetrain"]["final_drive_ratio"]), 3.73)
        metrics = vt.compute_drivetrain_metrics()
        self.assertEqual(float(metrics["stock_final_drive"]), 3.73)
        self.assertEqual(float(metrics["final_drive_ratio"]), 3.73)

    def test_validate_rejects_out_of_range_and_wrong_length(self):
        cal = self.ecu.read_calibration()
        cal["maps"]["fuel_afr"]["rows"]["WOT (100% Load)"][0] = 0.50
        errors = self.ecu.validate_calibration(cal)
        self.assertTrue(any("fuel_afr.WOT (100% Load)[0]" in err for err in errors), errors)

        cal = self.ecu.read_calibration()
        cal["maps"]["idle_control"]["rows"]["A/C On Target"] = [1650.0, 1500.0]
        errors = self.ecu.validate_calibration(cal)
        self.assertTrue(any("idle_control.A/C On Target has 2 cells" in err for err in errors), errors)

        cal = self.ecu.read_calibration()
        cal["maps"]["shift_downshift"]["rows"]["2-1"][0] = 20.0
        errors = self.ecu.validate_calibration(cal)
        self.assertTrue(any("Hysteresis" in err for err in errors), errors)

    def test_experimental_mode_unlocks_virtual_edits_without_password(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "tuning.json"
            auth = vt.TuningAuth(config_path=config_path)
            self.assertTrue(auth.experimental_mode)
            self.assertTrue(auth.is_unlocked)
            auth.require_unlocked()

            auth.experimental_mode = False
            self.assertFalse(auth.is_unlocked)
            with self.assertRaises(vt.TuningLockedError):
                auth.require_unlocked()

            auth.set_password("test-pass")
            self.assertTrue(auth.is_password_set())
            self.assertTrue(auth.is_unlocked)
            stored = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(stored.get("algorithm"), "pbkdf2_sha256")
            self.assertNotIn("password", stored)
            self.assertNotIn("test-pass", config_path.read_text(encoding="utf-8"))
            mode = config_path.stat().st_mode & 0o777
            self.assertEqual(mode, 0o600)

            auth.lock()
            self.assertFalse(auth.is_unlocked)
            self.assertFalse(auth.unlock("wrong-pass"))
            self.assertTrue(auth.unlock("test-pass"))
            self.assertTrue(auth.is_unlocked)

            auth.experimental_mode = True
            auth.lock()
            self.assertTrue(auth.is_unlocked)

    def test_real_ecu_writes_stay_blocked_in_experimental_mode(self):
        auth = vt.TuningAuth(experimental_mode=True)
        self.assertTrue(auth.is_unlocked)
        backend = vt.RealLinkFlashBackend("/dev/ttyUSB0")
        with self.assertRaises(vt.RealEcuBlockedError):
            backend.flash_and_verify(self.ecu.read_calibration(), auth)
        with self.assertRaises(vt.RealEcuBlockedError):
            backend.read_back()

        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp) / "tune.json"
            self.ecu.export_profile(profile, self.ecu.read_calibration())
            rc = vt.run_tuning_cli(
                ["apply", str(profile)],
                port="/dev/ttyUSB0",
                json_mode=True,
                experimental_mode=True,
                config_path=Path(tmp) / "tuning.json",
            )
            self.assertEqual(rc, 1)

    def test_cli_apply_demo_without_password_in_experimental_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp) / "tune.json"
            self.ecu.export_profile(profile, self.ecu.read_calibration())
            rc = vt.run_tuning_cli(
                ["apply", str(profile)],
                port="DEMO",
                json_mode=True,
                experimental_mode=True,
                config_path=Path(tmp) / "tuning.json",
            )
            self.assertEqual(rc, 0)

            locked_rc = vt.run_tuning_cli(
                ["apply", str(profile)],
                port="DEMO",
                json_mode=True,
                lock_password=True,
                config_path=Path(tmp) / "tuning.json",
            )
            self.assertEqual(locked_rc, 2)


if __name__ == "__main__":
    unittest.main()
