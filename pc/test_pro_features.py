"""Comprehensive tests for pro mechanic scan tool features (DEMO mode, all 3 vehicles).

    .venv/bin/python pc/test_pro_features.py
"""

import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from fj_obd import open_link as open_fj
from pro_obd import (
    LiveStats,
    SessionPlayer,
    SessionRecorder,
    UNIMPLEMENTED_PRO_FEATURES,
    decode_uasid_value,
    parse_mode06_records,
    parse_readiness_pid01,
    parse_readiness_pid41,
    presets_for_vehicle,
    read_freeze_frame,
    read_im_readiness,
    read_mode06,
    read_vehicle_info,
    run_health_check,
)
from pro_report import export_health_report, render_html_report
from trx_obd import SecureGatewayError, TRX_BY_PID, open_link as open_trx
from xj_scan import connect as open_xj

PY = sys.executable


def check(cond, msg):
    if not cond:
        raise SystemExit("FAIL: " + msg)


def run_cli(*args):
    return subprocess.run([PY, "xj_scan.py", *args], cwd=HERE, capture_output=True, text=True, timeout=60)


def test_trx_pro_features_and_readonly():
    link = open_trx("DEMO", "elm", lambda s: None)
    try:
        # Mode 09
        vi = read_vehicle_info(link, "trx")
        check(vi["vin"] == "DEMOTRXSIMULATED1", f"TRX VIN {vi['vin']}")
        check(vi["calid"] == ["68551234AA"], f"TRX CALID {vi['calid']}")
        check(vi["cvn"] == ["A1B2C3D4"], f"TRX CVN {vi['cvn']}")
        check(vi["ecu_name"] == "ECM-EngineControl", f"TRX ECU {vi['ecu_name']}")

        # I/M Readiness (PIDs 01, 41, 21, 31, 4D, 4E)
        rd = read_im_readiness(link, "trx")
        check(rd["supported"], "TRX readiness should be supported")
        sc = rd["since_clear"]
        check(sc is not None and sc["mil_on"] is True and sc["dtc_count"] == 2, f"TRX PID 01: {sc}")
        check(sc["supported_count"] == 8 and sc["complete_count"] == 7 and sc["incomplete_count"] == 1,
              f"TRX monitor counts: {sc}")
        evap = [m for m in sc["monitors"] if "EVAP" in m["name"]][0]
        check(evap["status"] == "Incomplete", f"TRX EVAP should be Incomplete: {evap}")
        tc = rd["this_cycle"]
        check(tc is not None and tc["incomplete_count"] == 2, f"TRX PID 41: {tc}")
        check(rd["distance_mil_km"] == 42, f"PID 21: {rd['distance_mil_km']}")
        check(rd["distance_since_clear_km"] == 1280, f"PID 31: {rd['distance_since_clear_km']}")
        check(rd["time_mil_min"] == 55, f"PID 4D: {rd['time_mil_min']}")
        check(rd["time_since_clear_min"] == 1440, f"PID 4E: {rd['time_since_clear_min']}")

        # Freeze Frame (Mode 02)
        ff = read_freeze_frame(link, "trx")
        check(ff["supported"] and ff["dtc"] == "P0300", f"TRX freeze DTC: {ff}")
        check(len(ff["readings"]) >= 12, f"TRX freeze readings count: {len(ff['readings'])}")

        # Mode 06
        m6 = read_mode06(link, "trx")
        check(m6["supported"] and len(m6["tests"]) == 6, f"TRX mode06: {m6}")
        check(m6["pass_count"] == 5 and m6["fail_count"] == 1, f"TRX mode06 pass/fail: {m6}")

        # Full health check
        rep = run_health_check(link, "trx")
        check(rep["overall_status"] == "ATTENTION REQUIRED", f"TRX status: {rep['overall_status']}")
        check(rep["mil_on"] is True and rep["total_dtcs"] == 2, f"TRX summary: {rep}")
        check(len(rep["live_snapshot"]) >= 5, "TRX live snapshot empty")
        check(len(rep["unimplemented_pro_features"]) == len(UNIMPLEMENTED_PRO_FEATURES), "unimplemented list")

        # TRX must STILL refuse Mode 04 / any write!
        blocked = False
        try:
            link.request(bytes([0x04]))
        except SecureGatewayError:
            blocked = True
        check(blocked, "TRX MUST block Mode 04 with SecureGatewayError")
    finally:
        link.close()


def test_fj_pro_features_and_clear_effect():
    link = open_fj("DEMO", "elm", lambda s: None)
    try:
        vi = read_vehicle_info(link, "fj")
        check(vi["vin"] == "DEMOFJ1SIMULATED1", f"FJ VIN {vi['vin']}")
        check(vi["calid"] == ["33583000"], f"FJ CALID {vi['calid']}")
        check(vi["cvn"] == ["5E7A2012"], f"FJ CVN {vi['cvn']}")

        rd = read_im_readiness(link, "fj")
        check(rd["supported"] and rd["since_clear"]["mil_on"] is True, f"FJ PID 01: {rd}")
        check(rd["distance_mil_km"] == 18 and rd["distance_since_clear_km"] == 3420, f"FJ distances: {rd}")

        ff = read_freeze_frame(link, "fj")
        check(ff["dtc"] == "P0456" and len(ff["readings"]) >= 12, f"FJ freeze frame: {ff}")

        m6 = read_mode06(link, "fj")
        check(m6["pass_count"] == 4 and m6["fail_count"] == 1, f"FJ mode06: {m6}")

        # Clear codes on FJ (allowed!) -> MIL off, freeze frame cleared, readiness reset
        link.clear_codes()
        rd2 = read_im_readiness(link, "fj")
        check(rd2["since_clear"]["mil_on"] is False and rd2["distance_since_clear_km"] == 0, f"FJ post-clear: {rd2}")
        ff2 = read_freeze_frame(link, "fj")
        check(ff2["dtc"] is None, f"FJ freeze frame should clear: {ff2}")
    finally:
        link.close()


def test_xj_honest_pre_obd2():
    link = open_xj("DEMO", True, "auto", lambda s: None)
    try:
        rep = run_health_check(link, "xj")
        check(rep["vehicle_info"]["vin"] is None, "XJ should not invent a Mode 09 VIN")
        check(rep["readiness"]["supported"] is False, "XJ should report readiness unsupported")
        check(rep["freeze_frame"]["supported"] is False, "XJ should report freeze frame unsupported")
        check(rep["mode06"]["supported"] is False, "XJ should report Mode 06 unsupported")
        check(len(rep["dtcs"]["stored"]) >= 1, "XJ should still read SCI fault codes")
        check(len(rep["live_snapshot"]) >= 5, "XJ should still include live SCI snapshot")
    finally:
        link.close()


def test_mode06_signed_and_unsigned_uasid():
    val, unit = decode_uasid_value(450, 0x0B)
    check(val == 0.45 and unit == "V", f"UASID 0x0B: {val} {unit}")
    # Signed negative two's complement: 0xFFF6 = -10 -> -0.10 V for UASID 0x8C
    sval, sunit = decode_uasid_value(0xFFF6, 0x8C)
    check(sval == -0.1 and sunit == "V", f"Signed UASID 0x8C: {sval} {sunit}")
    # Record parser PASS and FAIL
    rec_pass = bytes([0x46, 0x01, 0x01, 0x0B, 0x01, 0xC2, 0x01, 0x2C, 0x02, 0x58])
    parsed = parse_mode06_records(rec_pass)
    check(len(parsed) == 1 and parsed[0]["status"] == "PASS", f"Mode 06 parse: {parsed}")


def test_live_stats_presets_and_session_playback():
    st = LiveStats()
    for v in (1000, 2000, 3000):
        rec = st.update(0x0C, v)
    check(rec["min"] == 1000.0 and rec["max"] == 3000.0 and rec["avg"] == 2000.0, f"LiveStats: {rec}")

    for veh in ("xj", "trx", "fj"):
        pr = presets_for_vehicle(veh)
        check("Default" in pr and "All" in pr and "Engine" in pr and "Fuel" in pr, f"Presets for {veh}: {list(pr)}")
    check("Transmission" in presets_for_vehicle("fj"), "FJ must have Transmission preset")

    with tempfile.TemporaryDirectory() as tmp:
        rec = SessionRecorder("trx", [0x0C, 0x0D], TRX_BY_PID, out_dir=tmp)
        rec.write({0x0C: 800, 0x0D: 0})
        rec.write({0x0C: 2400, 0x0D: 45})
        rec.close()
        pl = SessionPlayer(rec.jsonl_path)
        check(len(pl) == 2 and pl.vehicle == "trx", f"SessionPlayer: len={len(pl)} veh={pl.vehicle}")
        check(pl.frame(1)["values"]["0C"] == 2400, f"Playback frame 1: {pl.frame(1)}")
        check(os.path.exists(rec.csv_path), "CSV session file should exist")

        # CLI playback check
        r = run_cli("--playback", rec.jsonl_path)
        check(r.returncode == 0 and "0C=2400" in r.stdout, f"CLI playback failed: {r.stdout} {r.stderr}")


def test_report_export_and_cli():
    with tempfile.TemporaryDirectory() as tmp:
        base = os.path.join(tmp, "trx_report")
        r = run_cli("--vehicle", "trx", "--cli", "DEMO", "--export-report", base)
        check(r.returncode == 0, f"CLI export failed: {r.stderr}")
        for ext in (".html", ".json", ".csv"):
            p = base + ext
            check(os.path.exists(p) and os.path.getsize(p) > 200, f"Missing or tiny report: {p}")
        with open(base + ".json", encoding="utf-8") as f:
            data = json.load(f)
        check(data["vehicle_info"]["vin"] == "DEMOTRXSIMULATED1", "JSON report VIN")
        with open(base + ".html", encoding="utf-8") as f:
            html_txt = f.read()
        check("DEMOTRXSIMULATED1" in html_txt and "P0300" in html_txt and "Pro-Tool Features Not Implemented" in html_txt,
              "HTML report missing key sections")


if __name__ == "__main__":
    test_trx_pro_features_and_readonly()
    test_fj_pro_features_and_clear_effect()
    test_xj_honest_pre_obd2()
    test_mode06_signed_and_unsigned_uasid()
    test_live_stats_presets_and_session_playback()
    test_report_export_and_cli()
    print("ok")
