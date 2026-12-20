"""Tests for mechanic reference data files, source URLs, DTC lookup, and CLI --reference."""

import json
import os
import subprocess
import sys
import unittest

PC_DIR = os.path.dirname(os.path.abspath(__file__))
if PC_DIR not in sys.path:
    sys.path.insert(0, PC_DIR)

import reference_data as rd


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


if __name__ == "__main__":
    unittest.main()
