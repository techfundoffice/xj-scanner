"""Unit tests for the FJ Cruiser virtual tuning tool and driving simulator.

    python pc/test_virtual_tuning.py
    python -m unittest discover -s pc -p "test_virtual_tuning.py"
"""

from __future__ import annotations

import copy
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PC_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(PC_DIR)
if PC_DIR not in sys.path:
    sys.path.insert(0, PC_DIR)

import virtual_tuning as vt  # noqa: E402
from fj_simulator import FJDriveSimulator  # noqa: E402

MAP_KEYS = (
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
EXPECTED_OBD_KEYS = (
    0x0C,
    0x0D,
    0x11,
    0x04,
    0x05,
    0x0E,
    0x24,
    "FJ_ATF_PAN_T",
    "FJ_ATF_TQC_T",
    "FJ_GEAR",
    "FJ_TQC_LOCKUP",
)
TEST_PASSWORD = "tune-pass-42"
SCAN_SCRIPT = os.path.join(PC_DIR, "xj_scan.py")


def _run_scan(*args, env=None, timeout=60):
    return subprocess.run(
        [sys.executable, SCAN_SCRIPT, *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )


def _isolated_env(home: str, password: str | None = None) -> dict:
    env = os.environ.copy()
    env["HOME"] = home
    env.pop("XJ_TUNING_PASSWORD", None)
    if password is not None:
        env["XJ_TUNING_PASSWORD"] = password
    return env


def _step_until(sim: FJDriveSimulator, steps: int, dt: float = 0.1) -> dict:
    state = None
    for _ in range(steps):
        state = sim.step(dt)
    return state


class TestCalibrationBlocks(unittest.TestCase):
    def setUp(self):
        vt._DEFINITIONS_CACHE = None
        self.ecu = vt.VirtualFJEcu()

    def test_all_twelve_blocks_load_and_validate(self):
        self.assertEqual(tuple(vt.MAP_KEYS), MAP_KEYS)
        cal = self.ecu.read_calibration()
        maps = cal.get("maps") or {}
        self.assertEqual(tuple(maps.keys()), MAP_KEYS)
        for key in MAP_KEYS:
            block = maps.get(key)
            self.assertIsInstance(block, dict, f"{key} missing")
            rows = block.get("rows")
            self.assertIsInstance(rows, dict, f"{key} rows missing")
            self.assertGreater(len(rows), 0, f"{key} has no rows")
            for row_name, values in rows.items():
                self.assertIsInstance(values, list, f"{key}.{row_name} is not a list")
                self.assertEqual(len(values), 7, f"{key}.{row_name} expected 7 cells")
        errors = self.ecu.validate_calibration(cal)
        self.assertEqual(errors, [], f"Default calibration failed validation: {errors}")
        stock_errors = self.ecu.validate_calibration(self.ecu.stock_calibration)
        self.assertEqual(stock_errors, [], f"Stock calibration failed validation: {stock_errors}")


class TestCalibrationValidation(unittest.TestCase):
    def setUp(self):
        vt._DEFINITIONS_CACHE = None
        self.ecu = vt.VirtualFJEcu()

    def test_rejects_out_of_bounds_values(self):
        cal = self.ecu.read_calibration()
        cal["maps"]["fuel_afr"]["rows"]["WOT (100% Load)"][0] = 0.50
        errors = self.ecu.validate_calibration(cal)
        self.assertTrue(
            any("fuel_afr.WOT (100% Load)[0]" in err and "outside" in err for err in errors),
            errors,
        )

        cal = self.ecu.read_calibration()
        cal["maps"]["shift_upshift"]["rows"]["1-2"][0] = 200.0
        errors = self.ecu.validate_calibration(cal)
        self.assertTrue(
            any("shift_upshift.1-2[0]" in err and "outside" in err for err in errors),
            errors,
        )

    def test_rejects_wrong_row_lengths(self):
        cal = self.ecu.read_calibration()
        cal["maps"]["idle_control"]["rows"]["A/C On Target"] = [1650.0, 1500.0]
        errors = self.ecu.validate_calibration(cal)
        self.assertTrue(
            any("idle_control.A/C On Target has 2 cells" in err for err in errors),
            errors,
        )

        cal = self.ecu.read_calibration()
        cal["maps"]["tcc_lockup"]["rows"]["5th Apply"] = [48.0] * 6
        errors = self.ecu.validate_calibration(cal)
        self.assertTrue(
            any("tcc_lockup.5th Apply has 6 cells" in err for err in errors),
            errors,
        )

    def test_rejects_downshift_not_below_upshift(self):
        cal = self.ecu.read_calibration()
        up = float(cal["maps"]["shift_upshift"]["rows"]["1-2"][0])
        cal["maps"]["shift_downshift"]["rows"]["2-1"][0] = up
        errors = self.ecu.validate_calibration(cal)
        self.assertTrue(any("Hysteresis" in err and "2-1" in err for err in errors), errors)

        cal = self.ecu.read_calibration()
        up = float(cal["maps"]["shift_upshift"]["rows"]["2-3"][3])
        cal["maps"]["shift_downshift"]["rows"]["3-2"][3] = up + 1.0
        errors = self.ecu.validate_calibration(cal)
        self.assertTrue(any("Hysteresis" in err and "3-2" in err for err in errors), errors)

    def test_rejects_tcc_release_not_below_apply(self):
        cal = self.ecu.read_calibration()
        apply_v = float(cal["maps"]["tcc_lockup"]["rows"]["3rd Apply"][0])
        cal["maps"]["tcc_lockup"]["rows"]["3rd Release"][0] = apply_v
        errors = self.ecu.validate_calibration(cal)
        self.assertTrue(
            any("TCC hysteresis" in err and "3rd Release" in err for err in errors),
            errors,
        )

        cal = self.ecu.read_calibration()
        apply_v = float(cal["maps"]["tcc_lockup"]["rows"]["4th Apply"][2])
        cal["maps"]["tcc_lockup"]["rows"]["4th Release"][2] = apply_v + 2.0
        errors = self.ecu.validate_calibration(cal)
        self.assertTrue(
            any("TCC hysteresis" in err and "4th Release" in err for err in errors),
            errors,
        )


class TestDrivetrainMath(unittest.TestCase):
    def setUp(self):
        vt._DEFINITIONS_CACHE = None
        self.ecu = vt.VirtualFJEcu()

    def test_default_profile_tire_and_final_drive(self):
        cal = self.ecu.read_calibration()
        drivetrain = cal["drivetrain"]
        self.assertEqual(drivetrain["tire_size"], "295/75R17")
        self.assertAlmostEqual(float(drivetrain["tire_diameter_in"]), 34.42, places=2)
        self.assertAlmostEqual(float(drivetrain["final_drive_ratio"]), 3.73, places=2)
        self.assertAlmostEqual(vt.parse_tire_diameter_in("295/75R17"), 34.42, places=2)

    def test_compute_drivetrain_metrics_default_profile(self):
        metrics = vt.compute_drivetrain_metrics()
        self.assertAlmostEqual(float(metrics["speedo_correction_factor"]), 0.9184, places=4)
        self.assertAlmostEqual(float(metrics["revs_per_mile"]), 585.9, places=1)
        self.assertAlmostEqual(float(metrics["effective_final_drive"]), 3.425, places=3)
        self.assertAlmostEqual(float(metrics["indicated_60_actual_mph"]), 65.3, places=1)
        self.assertEqual(metrics["tire_size"], "295/75R17")
        self.assertAlmostEqual(float(metrics["tire_diameter_in"]), 34.42, places=2)
        self.assertAlmostEqual(float(metrics["final_drive_ratio"]), 3.73, places=2)

    def test_recommend_tire_shift_adjustments_scales_and_validates(self):
        cal = self.ecu.read_calibration()
        before_up = list(cal["maps"]["shift_upshift"]["rows"]["1-2"])
        before_tcc = list(cal["maps"]["tcc_lockup"]["rows"]["3rd Apply"])
        adjusted, summary = vt.recommend_tire_shift_adjustments(cal, self.ecu.definitions)
        self.assertTrue(summary)
        self.assertIn("295/75R17", summary)
        after_up = adjusted["maps"]["shift_upshift"]["rows"]["1-2"]
        after_down = adjusted["maps"]["shift_downshift"]["rows"]["2-1"]
        after_tcc_apply = adjusted["maps"]["tcc_lockup"]["rows"]["3rd Apply"]
        after_tcc_release = adjusted["maps"]["tcc_lockup"]["rows"]["3rd Release"]
        self.assertNotEqual(after_up, before_up)
        self.assertNotEqual(after_tcc_apply, before_tcc)
        self.assertGreater(after_up[-1], before_up[-1])
        for idx in range(7):
            self.assertLess(float(after_down[idx]), float(after_up[idx]))
            self.assertLess(float(after_tcc_release[idx]), float(after_tcc_apply[idx]))
        errors = self.ecu.validate_calibration(adjusted)
        self.assertEqual(errors, [], f"Recommended tire calibration failed validation: {errors}")


class TestExperimentalModeAndPassword(unittest.TestCase):
    def test_experimental_mode_default_unlocks_without_password(self):
        with tempfile.TemporaryDirectory() as tmp:
            auth = vt.TuningAuth(config_path=Path(tmp) / "tuning.json")
            self.assertTrue(auth.experimental_mode)
            self.assertTrue(auth.is_unlocked)
            auth.require_unlocked()

            auth.experimental_mode = False
            self.assertFalse(auth.experimental_mode)
            self.assertFalse(auth.is_unlocked)
            with self.assertRaises(vt.TuningLockedError):
                auth.require_unlocked()

            auth.set_password(TEST_PASSWORD)
            self.assertTrue(auth.unlock(TEST_PASSWORD))
            self.assertTrue(auth.is_unlocked)
            auth.require_unlocked()

    def test_password_auth_pbkdf2_lock_and_unlock(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "tuning.json"
            auth = vt.TuningAuth(config_path=config_path, experimental_mode=False)
            self.assertFalse(auth.is_password_set())
            self.assertFalse(auth.is_unlocked)

            auth.set_password(TEST_PASSWORD)
            self.assertTrue(config_path.is_file())
            raw = config_path.read_text(encoding="utf-8")
            stored = json.loads(raw)
            self.assertEqual(stored.get("algorithm"), "pbkdf2_sha256")
            self.assertEqual(int(stored.get("iterations")), vt.PBKDF2_ITERATIONS)
            self.assertTrue(stored.get("salt"))
            self.assertTrue(stored.get("hash"))
            self.assertNotEqual(stored.get("hash"), TEST_PASSWORD)
            self.assertNotIn(TEST_PASSWORD, raw)
            self.assertNotIn("password", stored)
            if os.name == "posix":
                mode = stat.S_IMODE(config_path.stat().st_mode)
                self.assertEqual(mode, 0o600)

            auth.lock()
            self.assertFalse(auth.is_unlocked)
            self.assertFalse(auth.unlock("wrong-password"))
            self.assertFalse(auth.is_unlocked)

            ecu = vt.VirtualFJEcu()
            backend = vt.VirtualFlashBackend(ecu, port="DEMO")
            with self.assertRaises(vt.TuningLockedError):
                backend.flash_and_verify(ecu.read_calibration(), auth)

            self.assertTrue(auth.unlock(TEST_PASSWORD))
            self.assertTrue(auth.is_unlocked)
            result = backend.flash_and_verify(ecu.read_calibration(), auth)
            self.assertTrue(result.ok)
            self.assertTrue(result.verified)


class TestProgrammingSession(unittest.TestCase):
    def setUp(self):
        vt._DEFINITIONS_CACHE = None
        self.ecu = vt.VirtualFJEcu()

    def test_uds_programming_session_against_virtual_backend(self):
        auth = vt.TuningAuth(experimental_mode=True)
        backend = vt.VirtualFlashBackend(self.ecu, port="DEMO")
        cal = self.ecu.read_calibration()
        cal["maps"]["fuel_afr"]["rows"]["Cruise (25% Load)"][0] = 0.99
        revision_before = self.ecu.revision
        result = backend.flash_and_verify(cal, auth)

        self.assertTrue(result.ok)
        self.assertTrue(result.verified)
        self.assertEqual(result.checksum_written, result.checksum_readback)
        self.assertEqual(result.revision, revision_before + 1)
        self.assertEqual(self.ecu.revision, revision_before + 1)
        self.assertEqual(result.backend, "virtual")

        requests = [step.request_hex for step in result.steps]
        joined = " | ".join(requests)
        self.assertTrue(any(req.startswith("22 F1 81") for req in requests), joined)
        self.assertTrue(any(req.startswith("10 02") for req in requests), joined)
        self.assertTrue(any(req.startswith("27 01") for req in requests), joined)
        self.assertTrue(any(req.startswith("27 02") for req in requests), joined)
        self.assertTrue(any(req.startswith("2E") for req in requests), joined)
        self.assertTrue(any(req.startswith("34") for req in requests), joined)
        self.assertTrue(any(req.startswith("36") for req in requests), joined)
        self.assertTrue(any(req == "37" or req.startswith("37 ") for req in requests), joined)
        self.assertTrue(any(req.startswith("22 F1 90") for req in requests), joined)
        self.assertTrue(any(req.startswith("10 01") for req in requests), joined)
        self.assertTrue(all(step.status == "ok" for step in result.steps))

        readback = backend.read_back()
        self.assertEqual(self.ecu.checksum(readback), result.checksum_readback)
        self.assertAlmostEqual(
            float(readback["maps"]["fuel_afr"]["rows"]["Cruise (25% Load)"][0]),
            0.99,
            places=2,
        )


class TestRealEcuWriteRefusal(unittest.TestCase):
    def setUp(self):
        vt._DEFINITIONS_CACHE = None
        self.ecu = vt.VirtualFJEcu()
        self.cal = self.ecu.read_calibration()

    def _assert_blocked(self, auth):
        backend = vt.RealLinkFlashBackend("/dev/ttyUSB0")
        serial_mod = sys.modules.get("serial")
        patcher = None
        if serial_mod is not None:
            patcher = mock.patch.object(
                serial_mod,
                "Serial",
                side_effect=AssertionError("RealLinkFlashBackend must not open a serial port"),
            )
            patcher.start()
        try:
            with self.assertRaises(vt.RealEcuBlockedError) as ctx:
                backend.flash_and_verify(self.cal, auth)
            message = str(ctx.exception)
            self.assertIn("VF Tuner", message)
            self.assertIn("WiFlash", message)
            self.assertIn("Primary Calibration ID", message)
            with self.assertRaises(vt.RealEcuBlockedError) as ctx_read:
                backend.read_back()
            read_message = str(ctx_read.exception)
            self.assertIn("VF Tuner", read_message)
            self.assertIn("WiFlash", read_message)
            self.assertIn("Primary Calibration ID", read_message)
        finally:
            if patcher is not None:
                patcher.stop()

    def test_real_backend_blocked_in_experimental_mode(self):
        auth = vt.TuningAuth(experimental_mode=True)
        self.assertTrue(auth.is_unlocked)
        self._assert_blocked(auth)

    def test_real_backend_blocked_after_password_unlock(self):
        with tempfile.TemporaryDirectory() as tmp:
            auth = vt.TuningAuth(config_path=Path(tmp) / "tuning.json", experimental_mode=False)
            auth.set_password(TEST_PASSWORD)
            self.assertTrue(auth.unlock(TEST_PASSWORD))
            self.assertTrue(auth.is_unlocked)
            self._assert_blocked(auth)


class TestProfileRoundTrip(unittest.TestCase):
    def setUp(self):
        vt._DEFINITIONS_CACHE = None
        self.ecu = vt.VirtualFJEcu()

    def test_export_import_json_round_trip_and_diff(self):
        before = self.ecu.read_calibration()
        after = copy.deepcopy(before)
        after["maps"]["shift_upshift"]["rows"]["1-2"][0] = 13.0
        after["limiters"]["speed_limiter_mph"]["value"] = 100
        errors = self.ecu.validate_calibration(after)
        self.assertEqual(errors, [], errors)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fj_tune.json"
            exported = self.ecu.export_profile(path, after, name="Round Trip Tune", notes="unit test")
            self.assertTrue(exported.is_file())
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload.get("format"), vt.PROFILE_FORMAT)
            self.assertTrue(payload.get("simulation_only"))
            imported = self.ecu.import_profile(path)

        imported_cal = imported["calibration"]
        self.assertEqual(
            imported_cal["maps"]["shift_upshift"]["rows"]["1-2"][0],
            after["maps"]["shift_upshift"]["rows"]["1-2"][0],
        )
        self.assertEqual(
            vt._limiter_value(imported_cal["limiters"]["speed_limiter_mph"]),
            100.0,
        )
        self.assertEqual(self.ecu.checksum(imported_cal), self.ecu.checksum(after))
        self.assertEqual(imported["name"], "Round Trip Tune")

        diff = self.ecu.diff_calibrations(before, imported_cal)
        self.assertTrue(diff)
        shift_changes = [
            item for item in diff
            if item.get("section") == "shift_upshift" and item.get("row") == "1-2"
        ]
        self.assertTrue(shift_changes, diff)
        self.assertEqual(shift_changes[0]["before"], 12.0)
        self.assertEqual(shift_changes[0]["after"], 13.0)
        limiter_changes = [
            item for item in diff
            if item.get("section") == "limiters" and item.get("row") == "speed_limiter_mph"
        ]
        self.assertTrue(limiter_changes, diff)
        self.assertEqual(limiter_changes[0]["after"], 100.0)
        self.assertEqual(self.ecu.diff_calibrations(before, before), [])


class TestTuningContext(unittest.TestCase):
    def test_load_tuning_context_includes_reference_pids_and_disclaimer(self):
        ctx = vt.load_tuning_context()
        self.assertTrue(ctx.get("disclaimer"))
        self.assertIn("simulation", str(ctx.get("disclaimer")).lower())
        self.assertTrue(ctx.get("simulation_only"))
        summary = ctx.get("reference_summary") or {}
        self.assertTrue(summary.get("vehicle") or summary.get("engine") or summary.get("transmission"))
        commands = [str(item.get("command") or "") for item in (ctx.get("enhanced_pids") or [])]
        self.assertIn("21 82", commands)
        self.assertIn("21 85", commands)
        self.assertIn("index_status", ctx)
        self.assertIsInstance(ctx.get("manual_hits"), list)

    def test_load_tuning_context_handles_missing_or_failing_manuals_index(self):
        with mock.patch.dict(sys.modules, {"manuals_index": None}):
            ctx = vt.load_tuning_context(query="A750F shift")
        self.assertTrue(ctx.get("disclaimer"))
        self.assertEqual(ctx.get("manual_hits"), [])
        self.assertIn("unavailable", str(ctx.get("index_status")).lower())

        fake_index = mock.Mock()
        fake_index.IndexError_ = type("IndexError_", (Exception,), {})
        fake_index.search.side_effect = fake_index.IndexError_(
            "No manuals index yet. Run:  xj_scan.py --manuals ingest all"
        )
        with mock.patch.dict(sys.modules, {"manuals_index": fake_index}):
            ctx = vt.load_tuning_context(query="torque converter")
        self.assertEqual(ctx.get("manual_hits"), [])
        self.assertIn("No manuals index", str(ctx.get("index_status")))

        fake_ok = mock.Mock()
        fake_ok.IndexError_ = type("IndexError_", (Exception,), {})
        fake_ok.search.return_value = [{
            "doc_id": "om-us",
            "title": "Owner Manual",
            "page": 12,
            "text": "A750F",
        }]
        with mock.patch.dict(sys.modules, {"manuals_index": fake_ok}):
            ctx = vt.load_tuning_context(query="A750F")
        self.assertEqual(len(ctx.get("manual_hits") or []), 1)
        self.assertEqual(ctx.get("index_status"), "ok")


class TestTuningCli(unittest.TestCase):
    def test_cli_show_json(self):
        result = _run_scan("--vehicle", "fj", "--cli", "DEMO", "--tuning", "show", "--json")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        payload = json.loads(result.stdout)
        self.assertTrue(payload.get("ok"))
        self.assertTrue(payload.get("experimental_mode"))
        cal = payload.get("calibration") or {}
        self.assertEqual((cal.get("drivetrain") or {}).get("tire_size"), "295/75R17")
        metrics = payload.get("drivetrain_metrics") or {}
        self.assertAlmostEqual(float(metrics.get("speedo_correction_factor")), 0.9184, places=4)

    def test_cli_recommend_tires_json(self):
        result = _run_scan(
            "--vehicle", "fj", "--cli", "DEMO", "--tuning", "recommend-tires", "--json"
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        payload = json.loads(result.stdout)
        self.assertTrue(payload.get("ok"))
        metrics = payload.get("metrics") or {}
        self.assertAlmostEqual(float(metrics.get("revs_per_mile")), 585.9, places=1)
        self.assertAlmostEqual(float(metrics.get("effective_final_drive")), 3.425, places=3)
        cal = payload.get("calibration") or {}
        ecu = vt.VirtualFJEcu()
        self.assertEqual(ecu.validate_calibration(cal), [])

    def test_cli_export_and_apply_demo_experimental_and_password(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile = str(Path(tmp) / "demo_tune.json")
            env = _isolated_env(tmp)
            export = _run_scan(
                "--vehicle", "fj", "--cli", "DEMO", "--tuning", "export", profile, "--json",
                env=env,
            )
            self.assertEqual(export.returncode, 0, export.stderr + export.stdout)
            self.assertTrue(Path(profile).is_file())

            apply_exp = _run_scan(
                "--vehicle", "fj", "--cli", "DEMO", "--tuning", "apply", profile, "--json",
                env=env,
            )
            self.assertEqual(apply_exp.returncode, 0, apply_exp.stderr + apply_exp.stdout)
            applied = json.loads(apply_exp.stdout)
            self.assertTrue(applied.get("ok"))
            self.assertTrue(applied.get("verified"))
            self.assertEqual(applied.get("checksum_written"), applied.get("checksum_readback"))

            unlock = _run_scan(
                "--vehicle", "fj", "--cli", "DEMO", "--tuning", "unlock", "--json",
                env=_isolated_env(tmp, TEST_PASSWORD),
            )
            self.assertEqual(unlock.returncode, 0, unlock.stderr + unlock.stdout)

            apply_locked = _run_scan(
                "--vehicle", "fj", "--cli", "DEMO", "--tuning", "apply", profile,
                "--lock-password", "--json",
                env=_isolated_env(tmp, TEST_PASSWORD),
            )
            self.assertEqual(apply_locked.returncode, 0, apply_locked.stderr + apply_locked.stdout)
            locked_payload = json.loads(apply_locked.stdout)
            self.assertTrue(locked_payload.get("ok"))
            self.assertTrue(locked_payload.get("verified"))

    def test_cli_apply_real_port_refuses_with_vf_tuner(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile = str(Path(tmp) / "real_tune.json")
            env = _isolated_env(tmp)
            export = _run_scan(
                "--vehicle", "fj", "--cli", "DEMO", "--tuning", "export", profile,
                env=env,
            )
            self.assertEqual(export.returncode, 0, export.stderr + export.stdout)
            refused = _run_scan(
                "--vehicle", "fj", "--cli", "/dev/ttyUSB0", "--tuning", "apply", profile,
                env=env,
            )
            self.assertNotEqual(refused.returncode, 0)
            combined = refused.stdout + refused.stderr
            self.assertIn("VF Tuner", combined)
            self.assertIn("WiFlash", combined)

    def test_cli_non_fj_vehicle_rejected(self):
        result = _run_scan("--vehicle", "xj", "--tuning", "show")
        self.assertNotEqual(result.returncode, 0)
        combined = result.stdout + result.stderr
        self.assertTrue(
            "fj" in combined.lower() or "FJ" in combined,
            combined,
        )


class TestFJDriveSimulator(unittest.TestCase):
    def setUp(self):
        vt._DEFINITIONS_CACHE = None
        self.ecu = vt.VirtualFJEcu()
        self.sim = FJDriveSimulator(self.ecu)

    def test_wot_pull_accelerates_and_shifts_through_gears(self):
        self.sim.apply_preset("wot")
        start = self.sim.step(0.1)
        gears_seen = {int(start["gear"])}
        last = start
        for _ in range(399):
            last = self.sim.step(0.1)
            gears_seen.add(int(last["gear"]))
        self.assertGreater(last["speed_mph"], start["speed_mph"])
        self.assertGreater(last["speed_mph"], 40.0)
        self.assertIn(1, gears_seen)
        self.assertIn(2, gears_seen)
        self.assertTrue(any(gear >= 3 for gear in gears_seen), gears_seen)
        self.assertGreaterEqual(len(self.sim.shift_log), 2)
        transitions = [(item["from_gear"], item["to_gear"]) for item in self.sim.shift_log]
        self.assertIn((1, 2), transitions)
        self.assertTrue(any(src == 2 and dst >= 3 for src, dst in transitions), transitions)

    def test_editing_active_tune_changes_simulator_output(self):
        baseline = FJDriveSimulator(vt.VirtualFJEcu())
        baseline.apply_preset("wot")
        base_state = _step_until(baseline, 250)
        base_max_speed = max(item["speed_mph"] for item in baseline.history)

        limited_ecu = vt.VirtualFJEcu()
        limited_ecu.current_calibration["limiters"]["speed_limiter_mph"]["value"] = 55
        limited = FJDriveSimulator(limited_ecu)
        limited.apply_preset("wot")
        _step_until(limited, 250)
        limited_max_speed = max(item["speed_mph"] for item in limited.history)
        self.assertLess(limited_max_speed, 60.0)
        self.assertLess(limited_max_speed, base_max_speed - 10.0)
        self.assertGreater(base_state["speed_mph"], 70.0)

        shift_ecu = vt.VirtualFJEcu()
        base_shift_sim = FJDriveSimulator(vt.VirtualFJEcu())
        base_shift_sim.set_throttle_pct(50.0)
        base_shift_sim.set_drive_mode("D")
        for _ in range(80):
            base_shift_sim.step(0.1)
            if base_shift_sim.shift_log:
                break
        self.assertTrue(base_shift_sim.shift_log)
        base_shift_speed = base_shift_sim.shift_log[0]["speed_mph"]

        raised = [v + 12.0 for v in shift_ecu.current_calibration["maps"]["shift_upshift"]["rows"]["1-2"]]
        shift_ecu.current_calibration["maps"]["shift_upshift"]["rows"]["1-2"] = raised
        raised_sim = FJDriveSimulator(shift_ecu)
        raised_sim.set_throttle_pct(50.0)
        raised_sim.set_drive_mode("D")
        for _ in range(120):
            raised_sim.step(0.1)
            if raised_sim.shift_log:
                break
        self.assertTrue(raised_sim.shift_log)
        self.assertGreater(raised_sim.shift_log[0]["speed_mph"], base_shift_speed + 5.0)

        fuel_ecu = vt.VirtualFJEcu()
        fuel_sim = FJDriveSimulator(fuel_ecu)
        fuel_sim.apply_preset("wot")
        before_fuel = fuel_sim.step(0.1)
        for row_name in list(fuel_ecu.current_calibration["maps"]["fuel_afr"]["rows"]):
            fuel_ecu.current_calibration["maps"]["fuel_afr"]["rows"][row_name] = [0.80] * 7
        after_fuel = fuel_sim.step(0.1)
        self.assertNotAlmostEqual(after_fuel["afr"], before_fuel["afr"], places=2)
        self.assertAlmostEqual(after_fuel["target_lambda"], 0.80, places=2)

        timing_ecu = vt.VirtualFJEcu()
        timing_sim = FJDriveSimulator(timing_ecu)
        timing_sim.apply_preset("wot")
        before_timing = timing_sim.step(0.1)
        for row_name in list(timing_ecu.current_calibration["maps"]["ignition_timing"]["rows"]):
            timing_ecu.current_calibration["maps"]["ignition_timing"]["rows"][row_name] = [10.0] * 7
        after_timing = timing_sim.step(0.1)
        self.assertNotAlmostEqual(
            after_timing["spark_timing_deg"], before_timing["spark_timing_deg"], places=1
        )
        self.assertAlmostEqual(after_timing["spark_timing_deg"], 10.0, places=1)

    def test_obd_snapshot_includes_expected_fj_pids(self):
        self.sim.apply_preset("city")
        state = self.sim.step(0.1)
        snapshot = self.sim.to_obd_snapshot(state)
        for key in EXPECTED_OBD_KEYS:
            self.assertIn(key, snapshot)
        self.assertGreater(float(snapshot[0x0C]), 0.0)
        self.assertGreaterEqual(float(snapshot[0x0D]), 0.0)
        self.assertIn(int(snapshot["FJ_GEAR"]), (1, 2, 3, 4, 5))
        self.assertIn(int(snapshot["FJ_TQC_LOCKUP"]), (0, 1))

    def test_recording_save_and_load_round_trip(self):
        self.sim.apply_preset("wot")
        self.sim.start_recording()
        for _ in range(12):
            self.sim.step(0.1)
        samples = self.sim.stop_recording()
        self.assertEqual(len(samples), 12)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sim_recording.json"
            saved = self.sim.save_recording(path)
            self.assertTrue(saved.is_file())
            loaded = self.sim.load_recording(path)

        self.assertEqual(loaded.get("format"), "xj-scanner-sim-recording-v1")
        self.assertEqual(len(loaded.get("samples") or []), 12)
        self.assertEqual(loaded["samples"][0]["gear"], samples[0]["gear"])
        self.assertAlmostEqual(
            float(loaded["samples"][-1]["speed_mph"]),
            float(samples[-1]["speed_mph"]),
            places=3,
        )
        self.assertEqual(loaded.get("tune_checksum"), self.ecu.checksum(self.ecu.read_calibration()))
        drivetrain = loaded.get("drivetrain") or {}
        self.assertEqual(drivetrain.get("tire_size"), "295/75R17")


if __name__ == "__main__":
    unittest.main()
